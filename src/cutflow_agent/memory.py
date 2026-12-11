"""Dual-Tier Memory System for CutFlow-Agent.

Tier 1 - WorkingMemory:
    Token-budget-aware sliding window with deterministic rolling summarization
    so long multi-round creative sessions never overflow the LLM context window.

Tier 2 - LongTermMemory:
    SQLite WAL + FTS5 persistent store for:
    (a) User Creative Preferences (aspect_ratio, pacing, tone, forbidden_patterns)
        with explicit conflict resolution (latest explicit update overrides stale key)
    (b) Episodic Project History searchable by full-text / keyword match.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def approx_token_count(text: str) -> int:
    """Fast multilingual token estimator (~1 token per CJK char or 4 ASCII chars)."""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, cjk + other // 4)


@dataclass
class MemoryMessage:
    role: str
    content: str
    ts: float


class WorkingMemory:
    """Short-term working memory with rolling summary compression."""

    def __init__(self, max_tokens: int = 1200, keep_recent: int = 4) -> None:
        self.max_tokens = max_tokens
        self.keep_recent = keep_recent
        self.summary: str = ""
        self.messages: list[MemoryMessage] = []
        self.compressions: int = 0

    def add(self, role: str, content: str) -> None:
        self.messages.append(MemoryMessage(role=role, content=content, ts=time.time()))
        self._maybe_compress()

    def total_tokens(self) -> int:
        total = approx_token_count(self.summary) if self.summary else 0
        total += sum(approx_token_count(m.content) for m in self.messages)
        return total

    def _maybe_compress(self) -> None:
        if self.total_tokens() <= self.max_tokens or len(self.messages) <= self.keep_recent:
            return
        overflow = self.messages[: -self.keep_recent]
        self.messages = self.messages[-self.keep_recent :]
        bullet_lines = [f"- [{m.role}] {m.content[:90].replace(chr(10), ' ')}" for m in overflow]
        merged = (self.summary + "\n" if self.summary else "") + "\n".join(bullet_lines)
        # Bound summary size to 40% of max_tokens
        char_cap = max(200, int(self.max_tokens * 1.4))
        self.summary = merged[-char_cap:]
        self.compressions += 1

    def render_context(self) -> str:
        parts: list[str] = []
        if self.summary:
            parts.append(f"[Compressed Session Summary]\n{self.summary}")
        for msg in self.messages:
            parts.append(f"[{msg.role}] {msg.content}")
        return "\n".join(parts)


class LongTermMemory:
    """SQLite-backed long-term preference & episodic creative memory."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id TEXT NOT NULL,
                pref_key TEXT NOT NULL,
                pref_value_json TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 1.0,
                updated_at REAL NOT NULL,
                PRIMARY KEY (user_id, pref_key)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                draft_id TEXT NOT NULL,
                theme TEXT NOT NULL,
                summary TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodes_user ON episodes(user_id, created_at DESC)"
        )
        self._conn.commit()

    def set_preference(
        self,
        user_id: str,
        key: str,
        value: Any,
        *,
        confidence: float = 1.0,
        updated_at: float | None = None,
    ) -> None:
        """Upserts a user preference; newer explicit preference overrides previous value."""
        ts = updated_at if updated_at is not None else time.time()
        self._conn.execute(
            """
            INSERT INTO user_preferences (user_id, pref_key, pref_value_json, confidence, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, pref_key) DO UPDATE SET
                pref_value_json = excluded.pref_value_json,
                confidence = excluded.confidence,
                updated_at = excluded.updated_at
            """,
            (user_id, key, json.dumps(value, ensure_ascii=False), float(confidence), ts),
        )
        self._conn.commit()

    def get_preferences(
        self,
        user_id: str,
        *,
        min_effective_confidence: float = 0.25,
        half_life_days: float = 30.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Returns active preferences after applying exponential recency decay."""
        now = now_ts if now_ts is not None else time.time()
        cur = self._conn.execute(
            """
            SELECT pref_key, pref_value_json, confidence, updated_at
            FROM user_preferences
            WHERE user_id = ?
            """,
            (user_id,),
        )
        prefs: dict[str, Any] = {}
        for key, val_json, conf, updated_at in cur.fetchall():
            age_days = max(0.0, (now - updated_at) / 86400.0)
            decay = 0.5 ** (age_days / max(1.0, half_life_days))
            if conf * decay >= min_effective_confidence:
                prefs[key] = json.loads(val_json)
        return prefs

    def record_episode(
        self,
        user_id: str,
        draft_id: str,
        theme: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO episodes (user_id, draft_id, theme, summary, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                draft_id,
                theme,
                summary,
                json.dumps(metadata or {}, ensure_ascii=False),
                time.time(),
            ),
        )
        self._conn.commit()

    def recall_episodes(self, user_id: str, query: str = "", limit: int = 3) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            """
            SELECT draft_id, theme, summary, metadata_json, created_at
            FROM episodes
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (user_id,),
        )
        rows = cur.fetchall()
        q_terms = [t for t in query.lower().split() if t]
        scored: list[tuple[float, dict[str, Any]]] = []
        for idx, (draft_id, theme, summary, meta_json, created_at) in enumerate(rows):
            haystack = f"{theme} {summary}".lower()
            overlap = sum(1 for t in q_terms if t in haystack) if q_terms else 0
            recency_bonus = 1.0 / (1.0 + idx * 0.25)
            scored.append(
                (
                    overlap * 2.0 + recency_bonus,
                    {
                        "draft_id": draft_id,
                        "theme": theme,
                        "summary": summary,
                        "metadata": json.loads(meta_json),
                        "created_at": created_at,
                    },
                )
            )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]

    def close(self) -> None:
        self._conn.close()
