"""Cyclic StateGraph runtime with SQLite checkpointing and HITL interrupts.

Inspired by LangGraph's Pregel/StateGraph abstraction, implemented cleanly in
pure Python 3.12 so execution semantics (cyclic replanning, recursion guards,
durable checkpoint resume, and human-in-the-loop pauses) are transparent and testable.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

END = "__END__"

NodeFn = Callable[[dict[str, Any]], dict[str, Any]]
RouterFn = Callable[[dict[str, Any]], str]


@dataclass
class CheckpointRecord:
    """Durable execution snapshot persisted after each node transition."""

    thread_id: str
    step: int
    next_node: str
    status: str  # running | paused | completed | failed
    state: dict[str, Any]
    created_at: float


class SQLiteCheckpointer:
    """SQLite WAL-backed checkpoint store enabling fault recovery and HITL resume."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._is_memory = str(db_path) == ":memory:"
        self._db_path = str(db_path)
        if not self._is_memory:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS graph_checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id TEXT NOT NULL,
                step INTEGER NOT NULL,
                next_node TEXT NOT NULL,
                status TEXT NOT NULL,
                state_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ckpt_thread_step ON graph_checkpoints(thread_id, step DESC)"
        )
        self._conn.commit()

    def save(self, record: CheckpointRecord) -> None:
        payload = json.dumps(record.state, ensure_ascii=False, default=str)
        self._conn.execute(
            """
            INSERT INTO graph_checkpoints (thread_id, step, next_node, status, state_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                record.thread_id,
                record.step,
                record.next_node,
                record.status,
                payload,
                record.created_at,
            ),
        )
        self._conn.commit()

    def load_latest(self, thread_id: str) -> CheckpointRecord | None:
        cur = self._conn.execute(
            """
            SELECT thread_id, step, next_node, status, state_json, created_at
            FROM graph_checkpoints
            WHERE thread_id = ?
            ORDER BY step DESC, id DESC
            LIMIT 1
            """,
            (thread_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return CheckpointRecord(
            thread_id=row[0],
            step=row[1],
            next_node=row[2],
            status=row[3],
            state=json.loads(row[4]),
            created_at=row[5],
        )

    def save_revision(self, record: CheckpointRecord, expected: CheckpointRecord) -> None:
        """Compare-and-swap a revision so concurrent editors cannot silently overwrite."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            current = self.load_latest(record.thread_id)
            if current is None or (current.step, current.created_at) != (expected.step, expected.created_at):
                raise ValueError("Draft changed during refinement; reload and retry.")
            self.save(record)
        except BaseException:
            self._conn.rollback()
            raise

    def list_history(self, thread_id: str) -> list[CheckpointRecord]:
        cur = self._conn.execute(
            """
            SELECT thread_id, step, next_node, status, state_json, created_at
            FROM graph_checkpoints
            WHERE thread_id = ?
            ORDER BY step ASC, id ASC
            """,
            (thread_id,),
        )
        return [
            CheckpointRecord(
                thread_id=row[0],
                step=row[1],
                next_node=row[2],
                status=row[3],
                state=json.loads(row[4]),
                created_at=row[5],
            )
            for row in cur.fetchall()
        ]

    def close(self) -> None:
        self._conn.close()


@dataclass
class GraphRunResult:
    """Result returned by StateGraph.invoke / resume."""

    thread_id: str
    status: str  # completed | paused | max_steps_exceeded | failed
    steps_executed: int
    next_node: str
    state: dict[str, Any]
    trace: list[dict[str, Any]] = field(default_factory=list)


class StateGraph:
    """Deterministic cyclic state-machine orchestrator for Multi-Agent workflows."""

    def __init__(self, checkpointer: SQLiteCheckpointer | None = None) -> None:
        self._nodes: dict[str, NodeFn] = {}
        self._edges: dict[str, str] = {}
        self._conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]] = {}
        self._entry_point: str | None = None
        self._checkpointer = checkpointer

    def add_node(self, name: str, fn: NodeFn) -> "StateGraph":
        if name == END:
            raise ValueError(f"Reserved node name: {END}")
        self._nodes[name] = fn
        return self

    def set_entry_point(self, name: str) -> "StateGraph":
        if name not in self._nodes:
            raise KeyError(f"Entry point '{name}' is not a registered node.")
        self._entry_point = name
        return self

    def add_edge(self, source: str, target: str) -> "StateGraph":
        if source not in self._nodes:
            raise KeyError(f"Unknown source node '{source}'.")
        if target != END and target not in self._nodes:
            raise KeyError(f"Unknown target node '{target}'.")
        self._edges[source] = target
        return self

    def add_conditional_edges(
        self,
        source: str,
        router: RouterFn,
        mapping: dict[str, str],
    ) -> "StateGraph":
        if source not in self._nodes:
            raise KeyError(f"Unknown source node '{source}'.")
        for dest in mapping.values():
            if dest != END and dest not in self._nodes:
                raise KeyError(f"Unknown conditional target '{dest}'.")
        self._conditional_edges[source] = (router, mapping)
        return self

    def _resolve_next(self, current: str, state: dict[str, Any]) -> str:
        if current in self._conditional_edges:
            router, mapping = self._conditional_edges[current]
            branch = router(state)
            if branch not in mapping:
                raise KeyError(
                    f"Router for '{current}' returned unmapped branch '{branch}'. "
                    f"Available: {list(mapping.keys())}"
                )
            return mapping[branch]
        return self._edges.get(current, END)

    def invoke(
        self,
        initial_state: dict[str, Any],
        *,
        thread_id: str | None = None,
        max_steps: int = 25,
        interrupt_before: set[str] | None = None,
    ) -> GraphRunResult:
        if not self._entry_point:
            raise RuntimeError("StateGraph has no entry point configured.")
        tid = thread_id or f"thread_{uuid.uuid4().hex[:10]}"
        if self._checkpointer and self._checkpointer.load_latest(tid) is not None:
            raise ValueError("Thread already exists; use resume or refine instead of overwriting history.")
        state = copy.deepcopy(initial_state)
        state.setdefault("trace", [])
        return self._run_loop(
            thread_id=tid,
            state=state,
            current_node=self._entry_point,
            start_step=0,
            max_steps=max_steps,
            interrupt_before=interrupt_before or set(),
        )

    def resume(
        self,
        thread_id: str,
        *,
        state_patch: dict[str, Any] | None = None,
        max_steps: int = 25,
        interrupt_before: set[str] | None = None,
    ) -> GraphRunResult:
        if not self._checkpointer:
            raise RuntimeError("Cannot resume without a configured SQLiteCheckpointer.")
        record = self._checkpointer.load_latest(thread_id)
        if record is None:
            raise KeyError(f"No checkpoint found for thread_id='{thread_id}'.")
        if record.status == "completed" or record.next_node == END:
            return GraphRunResult(
                thread_id=thread_id,
                status="completed",
                steps_executed=record.step,
                next_node=END,
                state=record.state,
                trace=record.state.get("trace", []),
            )
        state = copy.deepcopy(record.state)
        if state_patch:
            state.update(state_patch)
        return self._run_loop(
            thread_id=thread_id,
            state=state,
            current_node=record.next_node,
            start_step=record.step,
            max_steps=max_steps,
            interrupt_before=interrupt_before or set(),
        )

    def _run_loop(
        self,
        *,
        thread_id: str,
        state: dict[str, Any],
        current_node: str,
        start_step: int,
        max_steps: int,
        interrupt_before: set[str],
    ) -> GraphRunResult:
        step = start_step
        node = current_node
        while node != END:
            if step >= max_steps:
                if self._checkpointer:
                    self._checkpointer.save(
                        CheckpointRecord(
                            thread_id=thread_id,
                            step=step,
                            next_node=node,
                            status="max_steps_exceeded",
                            state=state,
                            created_at=time.time(),
                        )
                    )
                return GraphRunResult(
                    thread_id=thread_id,
                    status="max_steps_exceeded",
                    steps_executed=step,
                    next_node=node,
                    state=state,
                    trace=state.get("trace", []),
                )

            if node in interrupt_before:
                if self._checkpointer:
                    self._checkpointer.save(
                        CheckpointRecord(
                            thread_id=thread_id,
                            step=step,
                            next_node=node,
                            status="paused",
                            state=state,
                            created_at=time.time(),
                        )
                    )
                return GraphRunResult(
                    thread_id=thread_id,
                    status="paused",
                    steps_executed=step,
                    next_node=node,
                    state=state,
                    trace=state.get("trace", []),
                )

            t0 = time.perf_counter()
            try:
                patch = self._nodes[node](state)
                if patch:
                    state.update(patch)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
                step += 1
                next_node = self._resolve_next(node, state)
                state["trace"].append(
                    {
                        "step": step,
                        "node": node,
                        "next_node": next_node,
                        "duration_ms": elapsed_ms,
                        "status": "ok",
                    }
                )
                status = "completed" if next_node == END else "running"
                if self._checkpointer:
                    self._checkpointer.save(
                        CheckpointRecord(
                            thread_id=thread_id,
                            step=step,
                            next_node=next_node,
                            status=status,
                            state=state,
                            created_at=time.time(),
                        )
                    )
                node = next_node
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
                state["trace"].append(
                    {
                        "step": step + 1,
                        "node": node,
                        "next_node": node,
                        "duration_ms": elapsed_ms,
                        "status": f"error: {type(exc).__name__}: {exc}",
                    }
                )
                if self._checkpointer:
                    self._checkpointer.save(
                        CheckpointRecord(
                            thread_id=thread_id,
                            step=step,
                            next_node=node,
                            status="failed",
                            state=state,
                            created_at=time.time(),
                        )
                    )
                raise

        return GraphRunResult(
            thread_id=thread_id,
            status="completed",
            steps_executed=step,
            next_node=END,
            state=state,
            trace=state.get("trace", []),
        )
