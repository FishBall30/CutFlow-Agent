"""Pluggable LLM planner interface supporting live OpenAI-compatible APIs and deterministic local CI mode.

Supports Doubao Ark, DeepSeek, OpenAI, or local AIGC-Gateway-Runtime endpoints
via `OPENAI_API_KEY` + `OPENAI_BASE_URL` + `OPENAI_MODEL` environment variables,
using pure Python stdlib `urllib.request` so there is zero SDK lock-in.
"""

from __future__ import annotations

import json
import os
import random
import re
import urllib.error
import urllib.request
import urllib.parse
from dataclasses import dataclass
from typing import Any

from .models import AspectRatio, CreativeBrief, StoryboardShot


@dataclass
class LLMConfig:
    api_key: str | None = None
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout_s: float = 20.0

    @classmethod
    def from_env(cls) -> "LLMConfig":
        return cls(
            api_key=os.environ.get("OPENAI_API_KEY") or os.environ.get("ARK_API_KEY"),
            base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        )


class CreativePlannerBackend:
    """Abstract planner interface for intent parsing and storyboard generation."""

    def parse_brief(
        self,
        user_id: str,
        raw_prompt: str,
        remembered_prefs: dict[str, Any],
    ) -> CreativeBrief:
        raise NotImplementedError

    def plan_storyboard(
        self,
        brief: CreativeBrief,
        *,
        critic_feedback: dict[str, Any] | None = None,
        attempt: int = 0,
        seed: int | None = None,
    ) -> list[StoryboardShot]:
        raise NotImplementedError


class DeterministicCreativePlanner(CreativePlannerBackend):
    """Rule + multilingual NLP structured planner for reproducible local execution & evaluation.

    Supports optional `flaky_first_pass_rate` to simulate realistic LLM formatting/duration
    imperfections on attempt 0 so the Critic -> Replan self-correction loop can be benchmarked.
    """

    def __init__(self, flaky_first_pass_rate: float = 0.0) -> None:
        self.flaky_first_pass_rate = max(0.0, min(1.0, flaky_first_pass_rate))

    def parse_brief(
        self,
        user_id: str,
        raw_prompt: str,
        remembered_prefs: dict[str, Any],
    ) -> CreativeBrief:
        text = raw_prompt.strip()
        lower = text.lower()

        # Duration extraction (e.g., "15秒", "10s", "20 秒")
        target_ms = int(remembered_prefs.get("target_duration_ms", 12000))
        dur_match = re.search(r"(\d{1,3})\s*(?:秒|s|sec)", lower)
        if dur_match:
            target_ms = max(4000, min(60000, int(dur_match.group(1)) * 1000))

        # Aspect ratio: explicit prompt always overrides remembered preference
        aspect_ratio: AspectRatio = remembered_prefs.get("aspect_ratio", "9:16")
        if "16:9" in lower or "横屏" in text:
            aspect_ratio = "16:9"
        elif "1:1" in lower or "方屏" in text or "正方形" in text:
            aspect_ratio = "1:1"
        elif "9:16" in lower or "竖屏" in text:
            aspect_ratio = "9:16"

        # Pacing
        pacing = remembered_prefs.get("pacing", "balanced")
        if any(k in text for k in ("卡点", "快节奏", "高燃", "fast", "beat")):
            pacing = "fast"
        elif any(k in text for k in ("慢节奏", "舒缓", "治愈", "禅意", "slow")):
            pacing = "slow"

        # Tone / mood
        tone = remembered_prefs.get("tone", "warm")
        if any(k in text for k in ("赛博", "科技", "数码", "极客", "电商", "tech")):
            tone = "tech"
        elif any(k in text for k in ("高燃", "街舞", "运动", "健身", "燃脂", "energetic")):
            tone = "energetic"
        elif any(k in text for k in ("史诗", "电影", "雪山", "航拍", "cinematic")):
            tone = "cinematic"
        elif any(k in text for k in ("国风", "茶", "安静", "雨夜", "calm")):
            tone = "calm"
        elif any(k in text for k in ("温暖", "治愈", "咖啡", "海边", "旅行", "美食", "萌宠", "warm")):
            tone = "warm"

        # Voiceover & subtitles flags
        require_vo = True
        if any(k in text for k in ("无配音", "纯画面", "不要配音", "no voiceover")):
            require_vo = False
        require_sub = True
        if any(k in text for k in ("无字幕", "不要字幕", "no subtitle")):
            require_sub = False

        # Forbidden patterns merged from long-term memory + explicit prompt
        forbidden: list[str] = list(remembered_prefs.get("forbidden_patterns", []))
        if any(k in text for k in ("不要感叹号", "禁用感叹号", "no exclamation")):
            for ch in ("！", "!"):
                if ch not in forbidden:
                    forbidden.append(ch)
        if any(k in text for k in ("不要促销词", "禁用买它")):
            for pat in ("买它", "限时抢购"):
                if pat not in forbidden:
                    forbidden.append(pat)

        theme = self._infer_theme(text)
        return CreativeBrief(
            user_id=user_id,
            raw_prompt=text,
            theme=theme,
            target_duration_ms=target_ms,
            aspect_ratio=aspect_ratio,
            pacing=pacing,
            tone=tone,
            require_voiceover=require_vo,
            require_subtitles=require_sub,
            forbidden_patterns=forbidden,
            constraints={
                "explicit_duration": dur_match is not None,
                "memory_applied": bool(remembered_prefs),
            },
        )

    @staticmethod
    def _infer_theme(text: str) -> str:
        theme_map = [
            (("旅行", "海边", "日落", "海岛", "雪山", "自驾", "vlog"), "旅行风景Vlog"),
            (("咖啡", "探店", "拿铁", "烘焙", "甜品"), "咖啡烘焙探店"),
            (("火锅", "美食", "吃播"), "烟火气美食探店"),
            (("耳机", "数码", "护肤", "美妆", "电商", "带货", "产品"), "爆款产品种草"),
            (("城市", "夜景", "赛博", "街舞", "卡点"), "都市节奏卡点大片"),
            (("健身", "晨跑", "运动", "燃脂"), "高燃运动打卡"),
            (("校园", "毕业", "青春"), "校园青春回忆录"),
            (("猫", "萌宠", "宠物"), "萌宠治愈日常"),
            (("国风", "茶", "古风"), "东方美学静物"),
            (("程序员", "极客", "桌面", "科普"), "极客科技科普"),
            (("雨夜", "文案", "书单", "情绪"), "情绪氛围图文"),
        ]
        for keys, label in theme_map:
            if any(k in text.lower() for k in keys):
                return label
        return "创意短视频作品"

    def plan_storyboard(
        self,
        brief: CreativeBrief,
        *,
        critic_feedback: dict[str, Any] | None = None,
        attempt: int = 0,
        seed: int | None = None,
    ) -> list[StoryboardShot]:
        rng = random.Random(seed if seed is not None else hash((brief.raw_prompt, attempt)) & 0xFFFF)

        # Pick shot count based on target duration & pacing
        ideal_shot_ms = {"fast": 2200, "balanced": 3000, "slow": 4000}.get(brief.pacing, 3000)
        n_shots = max(3, min(6, round(brief.target_duration_ms / ideal_shot_ms)))
        per_shot_ms = max(1500, brief.target_duration_ms // n_shots)

        # Simulate realistic first-pass LLM slips (e.g. overshoot duration or exclamation slip)
        inject_slip = (
            attempt == 0
            and critic_feedback is None
            and self.flaky_first_pass_rate > 0.0
            and rng.random() < self.flaky_first_pass_rate
        )
        if inject_slip:
            per_shot_ms = int(per_shot_ms * 1.48)

        arc_templates = [
            ("开场吸睛 Hook", "黄金三秒定调，迅速带入主题氛围"),
            ("主体核心展示", "中景切入核心亮点与细节特写"),
            ("情绪推进转场", "节奏推进与多视角切换增强沉浸感"),
            ("高潮记忆点", "视觉与文案双高潮强化完播记忆"),
            ("温暖收尾留白", "自然收束画面并引导点赞收藏"),
            ("彩蛋定格镜头", "品牌或个人签名式定格画面"),
        ]

        shots: list[StoryboardShot] = []
        remaining_ms = brief.target_duration_ms if not inject_slip else per_shot_ms * n_shots
        for idx in range(n_shots):
            stage_name, stage_desc = arc_templates[idx % len(arc_templates)]
            if idx == n_shots - 1 and not inject_slip:
                dur = max(1400, remaining_ms)
            else:
                dur = per_shot_ms
                remaining_ms -= dur

            narration = f"{brief.theme}{stage_name}，{stage_desc}"
            if inject_slip and ("！" in brief.forbidden_patterns or "!" in brief.forbidden_patterns):
                narration = narration + "！"
            elif brief.tone == "energetic" and "！" not in brief.forbidden_patterns:
                narration = narration + "！"
            else:
                narration = narration + "。"

            # Apply critic feedback explicitly during replanning attempts
            if critic_feedback:
                for pat in brief.forbidden_patterns:
                    if pat:
                        narration = narration.replace(pat, "")
                # Tighten narration when previous pass had A/V duration overshoot
                if any("duration" in issue.lower() or "deviates" in issue.lower() for issue in critic_feedback.get("issues", [])):
                    max_chars = max(6, int((dur / 230) * 0.72))
                    narration = narration[:max_chars].rstrip("，,") + "。"

            transition = "cut" if brief.pacing == "fast" else "crossfade"
            shots.append(
                StoryboardShot(
                    shot_id=f"shot_{idx + 1:02d}",
                    order=idx + 1,
                    visual_prompt=f"{brief.raw_prompt} | {stage_name} | {brief.tone} | {brief.aspect_ratio}",
                    narration=narration,
                    duration_ms=dur,
                    mood=brief.tone,
                    transition=transition,
                    preferred_tags=[brief.theme, brief.tone, brief.pacing],
                )
            )
        return shots


class OpenAICompatibleLLMClient(DeterministicCreativePlanner):
    """Live OpenAI-compatible planner that calls Chat Completions with JSON fallback."""

    def __init__(self, config: LLMConfig | None = None, *, allow_fallback: bool = False) -> None:
        super().__init__(flaky_first_pass_rate=0.0)
        self.config = config or LLMConfig.from_env()
        self.allow_fallback = allow_fallback
        self.calls: list[dict[str, Any]] = []
        parsed = urllib.parse.urlsplit(self.config.base_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
            raise ValueError("API base URL must not include credentials, query or fragment.")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}):
            raise ValueError("API endpoint requires HTTPS except for a loopback test server.")

    def _failure(self, category: str) -> None:
        self.calls.append({"source": "fallback" if self.allow_fallback else "error", "category": category})
        if not self.allow_fallback:
            raise RuntimeError(f"Live planner failed ({category}); no deterministic fallback was used.") from None

    def _chat_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any] | None:
        if not self.config.api_key:
            self._failure("missing_api_key")
            return None
        url = f"{self.config.base_url}/chat/completions"
        body = {
            "model": self.config.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_NoRedirect)
            with opener.open(req, timeout=self.config.timeout_s) as resp:
                raw = resp.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("response_too_large")
                data = json.loads(raw.decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                if not isinstance(parsed, dict):
                    raise ValueError("invalid_object")
                return parsed
        except (urllib.error.URLError, KeyError, ValueError, TypeError, IndexError, TimeoutError):
            self._failure("upstream_or_json_error")
            return None

    def plan_storyboard(
        self,
        brief: CreativeBrief,
        *,
        critic_feedback: dict[str, Any] | None = None,
        attempt: int = 0,
        seed: int | None = None,
    ) -> list[StoryboardShot]:
        sys_p = (
            "You are a senior CapCut/Jianying creative director agent. "
            "Output strict JSON with key 'shots': a list of objects containing "
            "shot_id, order, visual_prompt, narration, duration_ms, mood, transition."
        )
        usr_p = json.dumps(
            {"brief": brief.to_dict(), "critic_feedback": critic_feedback, "attempt": attempt},
            ensure_ascii=False,
        )
        parsed = self._chat_json(sys_p, usr_p)
        if parsed is not None:
            shots: list[StoryboardShot] = []
            try:
                items = parsed["shots"]
                if not isinstance(items, list) or not 1 <= len(items) <= 20:
                    raise ValueError("invalid_shot_count")
                ids, orders = set(), set()
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError("invalid_shot")
                    sid, order, duration = item["shot_id"], item["order"], item["duration_ms"]
                    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid) or sid in ids:
                        raise ValueError("invalid_shot_id")
                    if type(order) is not int or order < 1 or order in orders:
                        raise ValueError("invalid_order")
                    if type(duration) is not int or not 500 <= duration <= 60000:
                        raise ValueError("invalid_duration")
                    if any(not isinstance(item[k], str) or len(item[k]) > 2000 for k in ("visual_prompt", "narration")):
                        raise ValueError("invalid_text")
                    ids.add(sid)
                    orders.add(order)
                    shots.append(StoryboardShot(shot_id=sid, order=order, visual_prompt=item["visual_prompt"],
                        narration=item["narration"], duration_ms=duration, mood=str(item.get("mood", brief.tone)),
                        transition=str(item.get("transition", "crossfade"))))
                self.calls.append({"source": "http", "model": self.config.model, "shots": len(shots)})
                return shots
            except (KeyError, TypeError, ValueError):
                self._failure("invalid_storyboard_schema")
        # Fallback is explicit and recorded; HTTP fixture is not proof of external LLM inference.
        return super().plan_storyboard(brief, critic_feedback=critic_feedback, attempt=attempt, seed=seed)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward bearer credentials through an upstream redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Redirect rejected", headers, fp)
