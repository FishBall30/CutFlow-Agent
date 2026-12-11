"""Bounded edit grammar and dependency-aware media regeneration.

This is an explicit editing API, not an unrestricted natural-language agent.
Unsupported instructions fail before checkpoint or media mutation.
"""
from __future__ import annotations

import copy
import re
import time
import uuid
from typing import TYPE_CHECKING

from .media_engine import estimate_speech_duration_ms
from .models import CreativeBrief, StoryboardShot
from .state_graph import CheckpointRecord, GraphRunResult
from .timeline import TimelineCompiler

if TYPE_CHECKING:
    from .workflow import CutFlowOrchestrator


def parse_edits(instruction: str) -> list[tuple[str, object]]:
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000:
        raise ValueError("Instruction must contain 1..2000 characters.")
    # A quoted caption can contain commas; consume it as a complete instruction.
    caption = re.fullmatch(
        r'把第\s*(\d+)\s*个镜头(?:文案|旁白)改为(?:「([^「」]+)」|“([^“”]+)”|"([^"]+)")',
        instruction.strip(),
    )
    if caption:
        text = next(value for value in caption.groups()[1:] if value is not None)
        return [("caption", (int(caption[1]) - 1, text))]
    edits = []
    last_shot_index: int | None = None
    for part in re.split(r"[，,；;]", instruction):
        part = part.strip().rstrip("。")
        duration = re.fullmatch(r"(?:把)?第\s*(\d+)\s*个镜头(?:改短到|改成|改为|改到)\s*(\d+(?:\.\d+)?)\s*秒", part)
        aspect = re.fullmatch(r"(?:改用|改为|改成)\s*(16:9|9:16|1:1)\s*(?:横屏|竖屏|方屏)?", part)
        shot_tone = re.fullmatch(r"(?:把)?第\s*(\d+)\s*个镜头(?:语气更活泼|语气改为活泼|语气改成活泼)", part)
        if duration:
            last_shot_index = int(duration[1]) - 1
            edits.append(("duration", (last_shot_index, round(float(duration[2]) * 1000))))
        elif aspect:
            edits.append(("aspect", aspect[1]))
        elif part in {"去掉所有感叹号", "不要感叹号", "去掉感叹号"}:
            edits.append(("no_exclamation", True))
        elif part in {"语气更活泼", "语气改为活泼", "语气改成活泼"}:
            edits.append(("energetic", last_shot_index))
        elif part in {"全片语气更活泼", "所有镜头语气更活泼", "全片语气改为活泼"}:
            edits.append(("energetic", None))
            last_shot_index = None
        elif shot_tone:
            last_shot_index = int(shot_tone[1]) - 1
            edits.append(("energetic", last_shot_index))
        else:
            raise ValueError("Unsupported edit. Use shot duration, quoted caption, aspect ratio, exclamation removal or energetic tone.")
    return edits


def refine_draft(orch: CutFlowOrchestrator, thread_id: str, instruction: str,
                 expected_version: int | None, interrupt_before: set[str] | None,
                 require_review: bool = False) -> GraphRunResult:
    if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
        raise ValueError("expected_version must be a positive integer.")
    edits = parse_edits(instruction)
    record = orch.checkpointer.load_latest(thread_id)
    if record is None:
        raise KeyError(f"Unknown thread: {thread_id}")
    if record.status != "completed" and not (record.status == "paused" and record.next_node == "render_export"):
        raise ValueError("Refinement requires a completed draft or a pause before render_export.")
    state = copy.deepcopy(record.state)
    previous = state["draft"]
    version = int(previous["version"])
    if expected_version is not None and version != expected_version:
        raise ValueError("Stale draft version; reload before editing.")
    brief = CreativeBrief(**state["brief"])
    shots = sorted([StoryboardShot(**s) for s in state["shots"]], key=lambda s: s.order)
    old_shots = copy.deepcopy(shots)
    duration_changes: dict[int, int] = {}
    tone_scopes: list[dict[str, object]] = []
    for kind, value in edits:
        if kind in {"duration", "caption"}:
            index, data = value
            if not 0 <= index < len(shots):
                raise ValueError("Shot index outside current storyboard.")
            if kind == "duration":
                if not 500 <= data <= 60000:
                    raise ValueError("Shot duration must be 500..60000 ms.")
                if brief.require_voiceover and shots[index].narration and data < 1200:
                    raise ValueError("Local test-audio backend requires at least 1200 ms per narrated shot.")
                duration_changes[index] = data
                shots[index].duration_ms = data
            else:
                if len(data) > 1000:
                    raise ValueError("Caption exceeds 1000 characters.")
                shots[index].narration = data
        elif kind == "aspect":
            brief.aspect_ratio = value
        elif kind == "no_exclamation":
            brief.forbidden_patterns = list(dict.fromkeys(brief.forbidden_patterns + ["!", "！"]))
            for shot in shots:
                shot.narration = shot.narration.replace("!", "").replace("！", "")
        elif kind == "energetic":
            if value is None:
                brief.tone = "energetic"
                targets = shots
                tone_scopes.append({"scope": "all_shots", "tone": "energetic"})
            else:
                if not 0 <= value < len(shots):
                    raise ValueError("Shot index outside current storyboard.")
                targets = [shots[value]]
                tone_scopes.append({"scope": "shot", "shot_id": shots[value].shot_id, "tone": "energetic"})
            for shot in targets:
                shot.mood = "energetic"
                if not any(p in brief.forbidden_patterns for p in ("!", "！")):
                    shot.narration = shot.narration.rstrip("。！!") + "！"
    # Keep shortened shots exact: shorten the local test-audio copy, never lie about WAV length.
    trimmed = []
    for index, duration in duration_changes.items():
        if brief.require_voiceover:
            shot = shots[index]
            before = shot.narration
            while shot.narration and estimate_speech_duration_ms(shot.narration, brief.pacing) > duration:
                shot.narration = shot.narration[:-1]
            if before != shot.narration:
                trimmed.append(shot.shot_id)
    for shot in shots:
        if any(p and p in shot.narration for p in brief.forbidden_patterns):
            raise ValueError("Edited caption violates the draft's forbidden-pattern constraints.")

    calls = list(state.get("tool_calls", []))
    regenerated_frames, regenerated_audio = [], []
    revision_id = uuid.uuid4().hex[:12]

    def call(name, args):
        response = orch.mcp_client.call_tool(name, args)
        calls.append({"tool": name, "ok": True, "attempts": response["attempts"], "revision": version + 1})
        return response["result"]

    for old, shot in zip(old_shots, shots):
        artifact_id = f"{revision_id}_{shot.shot_id}_v{version + 1}"
        if (old.narration, old.mood, old.visual_prompt, state["brief"]["aspect_ratio"]) != (
                shot.narration, shot.mood, shot.visual_prompt, brief.aspect_ratio):
            result = call("generate_storyboard_frame", {"shot_id": artifact_id, "visual_prompt": shot.visual_prompt,
                "narration": shot.narration, "aspect_ratio": brief.aspect_ratio, "mood": shot.mood})
            shot.generated_frame_path = result["frame_path"]
            regenerated_frames.append(shot.shot_id)
        if brief.require_voiceover and old.narration != shot.narration:
            result = call("synthesize_voiceover", {"shot_id": artifact_id, "text": shot.narration, "pacing": brief.pacing})
            shot.voiceover_path = result["audio_path"]
            shot.voiceover_duration_ms = result["duration_ms"]
            regenerated_audio.append(shot.shot_id)

    draft = TimelineCompiler.compile_from_shots(shots, aspect_ratio=brief.aspect_ratio,
        include_voiceover=brief.require_voiceover, include_subtitles=brief.require_subtitles,
        draft_id=previous["draft_id"], metadata=dict(previous.get("metadata", {})))
    draft.version = version + 1
    draft.metadata.update({"tone": brief.tone, "revision_id": revision_id})
    # An explicit local duration edit changes the total target by its actual timeline delta.
    if duration_changes:
        brief.target_duration_ms += draft.total_duration_ms - previous["total_duration_ms"]
    validation = TimelineCompiler.validate(draft, target_duration_ms=brief.target_duration_ms)
    if not validation.valid:
        raise ValueError("Refinement produced an invalid timeline: " + "; ".join(validation.errors))
    refinement = {"instruction": instruction, "from_version": version, "to_version": version + 1,
        "regenerated_frames": regenerated_frames, "regenerated_audio": regenerated_audio,
        "reused_frames": len(shots) - len(regenerated_frames),
        "reused_audio": len(shots) - len(regenerated_audio) if brief.require_voiceover else 0,
        "trimmed_narrations": trimmed, "tone_scopes": tone_scopes, "export_recomposed": False}
    state.update({"brief": brief.to_dict(), "shots": [s.to_dict() for s in shots], "draft": draft.to_dict(),
        "tool_calls": calls, "timeline_validation": {"valid": validation.valid, "errors": validation.errors,
            "warnings": validation.warnings}, "last_refinement": refinement})
    state.pop("render_artifacts", None)
    state.pop("delivery_status", None)
    if require_review or "review_status" in state:
        state["review_status"] = "pending"
    state.update(orch._node_quality_critic(state))
    if not state["critic_passed"]:
        raise ValueError("Edited draft failed quality validation: " + "; ".join(state["critic_feedback"]["issues"]))
    state.setdefault("refinement_history", []).append(refinement)
    state["trace"].append({"step": record.step + 1, "node": "refine", "next_node": "render_export", "status": "ok"})
    orch.checkpointer.save_revision(CheckpointRecord(thread_id, record.step + 1, "render_export", "paused", state, time.time()), record)
    if state.get("review_status") == "pending":
        return GraphRunResult(thread_id, "paused", record.step + 1, "render_export", state, state["trace"])
    return orch.resume(thread_id, interrupt_before=interrupt_before)
