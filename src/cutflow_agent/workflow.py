"""Multi-Agent Creative Orchestration Workflow built on StateGraph + MCP + Dual-Tier Memory.

Graph topology:
    intent_clarifier
           |
           v
    script_planner <---------------------+
           |                             | (replan when Critic fails & retries left)
           v                             |
      asset_scout (MCP RAG)              |
           |                             |
           v                             |
    creative_executor (MCP tools)        |
           |                             |
           v                             |
    timeline_compiler                    |
           |                             |
           v                             |
      quality_critic --------------------+
           | (passed or budget exhausted)
           v
      render_export (MCP video/audio render + memory writeback)
           |
           v
         __END__
"""

from __future__ import annotations

from dataclasses import asdict
import copy
import time
import uuid
from pathlib import Path
from typing import Any

from .llm_client import CreativePlannerBackend, DeterministicCreativePlanner
from .mcp_protocol import MCPClient, MCPServer, build_creative_mcp_server
from .memory import LongTermMemory, WorkingMemory
from .models import CreativeBrief, CriticFeedback, StoryboardShot, TimelineDraft
from .state_graph import END, CheckpointRecord, GraphRunResult, SQLiteCheckpointer, StateGraph
from .timeline import TimelineCompiler


class CutFlowOrchestrator:
    """End-to-end Multi-Agent Creative Editing Runtime."""

    def __init__(
        self,
        workspace_dir: str | Path,
        *,
        planner: CreativePlannerBackend | None = None,
        mcp_server: MCPServer | None = None,
        long_term_memory: LongTermMemory | None = None,
        checkpointer: SQLiteCheckpointer | None = None,
        use_memory: bool = True,
        max_replans: int = 2,
        render_video: bool = True,
    ) -> None:
        # Checkpoints must remain usable when a later CLI process has another cwd.
        self.workspace_dir = Path(workspace_dir).expanduser().resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.planner = planner or DeterministicCreativePlanner()
        self.mcp_server = mcp_server or build_creative_mcp_server(self.workspace_dir)
        self.mcp_client = MCPClient(self.mcp_server, max_retries=2)
        self.mcp_client.initialize()
        self.long_term_memory = long_term_memory or LongTermMemory(self.workspace_dir / "memory.db")
        self.checkpointer = checkpointer or SQLiteCheckpointer(self.workspace_dir / "checkpoints.db")
        self.use_memory = use_memory
        self.max_replans = max_replans
        self.render_video = render_video
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        g = StateGraph(checkpointer=self.checkpointer)
        g.add_node("intent_clarifier", self._node_intent_clarifier)
        g.add_node("script_planner", self._node_script_planner)
        g.add_node("asset_scout", self._node_asset_scout)
        g.add_node("creative_executor", self._node_creative_executor)
        g.add_node("timeline_compiler", self._node_timeline_compiler)
        g.add_node("quality_critic", self._node_quality_critic)
        g.add_node("render_export", self._node_render_export)

        g.set_entry_point("intent_clarifier")
        g.add_edge("intent_clarifier", "script_planner")
        g.add_edge("script_planner", "asset_scout")
        g.add_edge("asset_scout", "creative_executor")
        g.add_edge("creative_executor", "timeline_compiler")
        g.add_edge("timeline_compiler", "quality_critic")
        g.add_conditional_edges(
            "quality_critic",
            self._route_after_critic,
            {"replan": "script_planner", "export": "render_export"},
        )
        g.add_edge("render_export", END)
        return g

    def run(
        self,
        prompt: str,
        *,
        user_id: str = "creator_default",
        thread_id: str | None = None,
        interrupt_before: set[str] | None = None,
        seed: int | None = None,
        require_review: bool = False,
    ) -> GraphRunResult:
        initial_state: dict[str, Any] = {
            "asset_namespace": uuid.uuid4().hex[:12],
            "user_id": user_id,
            "raw_prompt": prompt,
            "seed": seed,
            "replan_count": 0,
            "tool_calls": [],
            "working_memory_log": [],
        }
        if require_review:
            initial_state["review_status"] = "pending"
            interrupt_before = set(interrupt_before or ()) | {"render_export"}
        result = self.graph.invoke(
            initial_state,
            thread_id=thread_id,
            max_steps=30,
            interrupt_before=interrupt_before,
        )
        return self._delivery_result(result)

    def resume(
        self,
        thread_id: str,
        *,
        state_patch: dict[str, Any] | None = None,
        interrupt_before: set[str] | None = None,
    ) -> GraphRunResult:
        record = self.checkpointer.load_latest(thread_id)
        if record and "review_status" in record.state and state_patch:
            raise ValueError("Reviewed drafts cannot accept state_patch; use refine and an explicit review decision.")
        if record and record.state.get("review_status") == "rejected":
            raise ValueError("Draft was rejected; edit it or explicitly approve its current version before resuming.")
        if (record and record.state.get("review_status") == "pending"
                and "render_export" not in (interrupt_before or set())):
            raise ValueError("Review draft is pending approval; approve its current version before resuming.")
        result = self.graph.resume(
            thread_id,
            state_patch=state_patch,
            max_steps=(record.step if record else 0) + 30,
            interrupt_before=interrupt_before,
        )
        return self._delivery_result(result)

    @staticmethod
    def _delivery_result(result: GraphRunResult) -> GraphRunResult:
        if result.status == "completed" and result.state.get("delivery_status") == "quality_rejected":
            result.status = "quality_rejected"
        return result

    def begin_review(self, thread_id: str, *, expected_version: int) -> GraphRunResult:
        """Opt a legacy pre-export pause into durable review without changing its content."""
        record = self.checkpointer.load_latest(thread_id)
        if record is None:
            raise KeyError(f"Unknown thread: {thread_id}")
        if record.status != "paused" or record.next_node != "render_export":
            raise ValueError("Review requires a pause before render_export; edit completed drafts with refine(require_review=True).")
        if type(expected_version) is not int or expected_version != record.state["draft"]["version"]:
            raise ValueError("Stale review version; reload the storyboard before deciding.")
        if "review_status" not in record.state:
            state = copy.deepcopy(record.state)
            state["review_status"] = "pending"
            updated = CheckpointRecord(thread_id, record.step + 1, record.next_node, record.status, state, time.time())
            self.checkpointer.save_revision(updated, record)
            record = updated
        return GraphRunResult(thread_id, record.status, record.step, record.next_node, record.state,
                              record.state.get("trace", []))

    def review(self, thread_id: str, decision: str, *, expected_version: int) -> GraphRunResult:
        """Persist a version-bound human decision; approval alone resumes export."""
        if decision not in {"approve", "reject"}:
            raise ValueError("Review decision must be approve or reject.")
        record = self.checkpointer.load_latest(thread_id)
        if record is None:
            raise KeyError(f"Unknown thread: {thread_id}")
        if record.status != "paused" or record.next_node != "render_export":
            raise ValueError("Review requires a draft paused before render_export.")
        version = record.state["draft"]["version"]
        if type(expected_version) is not int or expected_version != version:
            raise ValueError("Stale review version; reload the storyboard before deciding.")
        if decision == "approve" and (not record.state.get("critic_passed")
                or not record.state.get("timeline_validation", {}).get("valid")):
            raise ValueError("Cannot approve a draft that failed the quality critic.")
        state = copy.deepcopy(record.state)
        state["review_status"] = "approved" if decision == "approve" else "rejected"
        state.setdefault("review_history", []).append({"decision": decision, "draft_version": version,
                                                       "created_at": time.time()})
        self.checkpointer.save_revision(CheckpointRecord(thread_id, record.step + 1,
            "render_export", "paused", state, time.time()), record)
        if decision == "reject":
            return GraphRunResult(thread_id, "rejected", record.step + 1, "render_export", state,
                                  state.get("trace", []))
        return self.resume(thread_id)

    def refine(self, thread_id: str, instruction: str, *, expected_version: int | None = None,
               interrupt_before: set[str] | None = None, require_review: bool = False) -> GraphRunResult:
        """Apply a validated local edit to a completed or pre-export paused draft."""
        from .refinement import refine_draft
        return refine_draft(self, thread_id, instruction, expected_version, interrupt_before, require_review)

    def _node_intent_clarifier(self, state: dict[str, Any]) -> dict[str, Any]:
        user_id = state["user_id"]
        raw_prompt = state["raw_prompt"]
        prefs = self.long_term_memory.get_preferences(user_id) if self.use_memory else {}
        episodes = (
            self.long_term_memory.recall_episodes(user_id, query=raw_prompt, limit=2)
            if self.use_memory
            else []
        )
        brief = self.planner.parse_brief(user_id, raw_prompt, prefs)
        wm = WorkingMemory(max_tokens=900)
        wm.add("user", raw_prompt)
        if prefs:
            wm.add("memory", f"Loaded preferences: {prefs}")
        return {
            "brief": brief.to_dict(),
            "remembered_prefs": prefs,
            "recalled_episodes": episodes,
            "working_context": wm.render_context(),
        }

    def _node_script_planner(self, state: dict[str, Any]) -> dict[str, Any]:
        brief = CreativeBrief(**state["brief"])
        attempt = int(state.get("replan_count", 0))
        critic_fb = state.get("critic_feedback")
        shots = self.planner.plan_storyboard(
            brief,
            critic_feedback=critic_fb,
            attempt=attempt,
            seed=state.get("seed"),
        )
        return {"shots": [s.to_dict() for s in shots], "planner_calls": list(getattr(self.planner, "calls", []))}

    def _node_asset_scout(self, state: dict[str, Any]) -> dict[str, Any]:
        brief = CreativeBrief(**state["brief"])
        shots = [StoryboardShot(**s) for s in state["shots"]]
        tool_calls = list(state.get("tool_calls", []))

        query = f"{brief.theme} {brief.raw_prompt} {brief.tone}"
        resp = self.mcp_client.call_tool(
            "search_cloud_album",
            {"query": query, "top_k": max(4, len(shots)), "aspect_ratio": brief.aspect_ratio},
        )
        tool_calls.append({"tool": "search_cloud_album", "ok": True, "attempts": resp["attempts"]})
        hits = resp["result"]["hits"]

        for idx, shot in enumerate(shots):
            if hits:
                chosen = hits[idx % len(hits)]["asset"]
                shot.asset_id = chosen["asset_id"]

        return {
            "shots": [s.to_dict() for s in shots],
            "matched_assets": [h["asset"] for h in hits],
            "tool_calls": tool_calls,
        }

    def _node_creative_executor(self, state: dict[str, Any]) -> dict[str, Any]:
        brief = CreativeBrief(**state["brief"])
        shots = [StoryboardShot(**s) for s in state["shots"]]
        tool_calls = list(state.get("tool_calls", []))
        replan_count = int(state.get("replan_count", 0))

        style = "energetic" if brief.tone == "energetic" else ("concise" if brief.pacing == "fast" else "warm")

        for shot in shots:
            # 1) Caption rewrite (only sanitize on replan or when forbidden patterns apply)
            if replan_count > 0 or brief.forbidden_patterns:
                rw_resp = self.mcp_client.call_tool(
                    "rewrite_caption",
                    {
                        "text": shot.narration,
                        "style": style,
                        "forbidden_patterns": brief.forbidden_patterns,
                    },
                )
                tool_calls.append({"tool": "rewrite_caption", "ok": True, "attempts": rw_resp["attempts"]})
                # On attempt 0 when planner intentionally slipped, preserve raw narration so Critic catches it
                if replan_count > 0 or not any(p in shot.narration for p in brief.forbidden_patterns):
                    shot.narration = rw_resp["result"]["rewritten"]

            # 2) Storyboard frame generation
            frame_resp = self.mcp_client.call_tool(
                "generate_storyboard_frame",
                {
                    "shot_id": f"{state['asset_namespace']}_{shot.shot_id}_r{replan_count}",
                    "visual_prompt": shot.visual_prompt,
                    "narration": shot.narration,
                    "aspect_ratio": brief.aspect_ratio,
                    "mood": shot.mood if shot.mood in {"warm", "energetic", "tech", "calm", "cinematic"} else "warm",
                },
            )
            tool_calls.append({"tool": "generate_storyboard_frame", "ok": True, "attempts": frame_resp["attempts"]})
            shot.generated_frame_path = frame_resp["result"]["frame_path"]

            # 3) Voiceover synthesis (optional)
            if brief.require_voiceover:
                vo_resp = self.mcp_client.call_tool(
                    "synthesize_voiceover",
                    {
                        "shot_id": f"{state['asset_namespace']}_{shot.shot_id}_r{replan_count}",
                        "text": shot.narration,
                        "pacing": brief.pacing,
                    },
                )
                tool_calls.append({"tool": "synthesize_voiceover", "ok": True, "attempts": vo_resp["attempts"]})
                shot.voiceover_path = vo_resp["result"]["audio_path"]
                shot.voiceover_duration_ms = int(vo_resp["result"]["duration_ms"])

        return {"shots": [s.to_dict() for s in shots], "tool_calls": tool_calls}

    def _node_timeline_compiler(self, state: dict[str, Any]) -> dict[str, Any]:
        brief = CreativeBrief(**state["brief"])
        shots = [StoryboardShot(**s) for s in state["shots"]]
        draft = TimelineCompiler.compile_from_shots(
            shots,
            aspect_ratio=brief.aspect_ratio,
            include_voiceover=brief.require_voiceover,
            include_subtitles=brief.require_subtitles,
            metadata={"theme": brief.theme, "user_id": brief.user_id, "tone": brief.tone},
        )
        validation = TimelineCompiler.validate(draft, target_duration_ms=brief.target_duration_ms)
        if not validation.valid:
            draft = TimelineCompiler.repair_overlaps_and_gaps(draft)
            validation = TimelineCompiler.validate(draft, target_duration_ms=brief.target_duration_ms)

        return {
            "draft": draft.to_dict(),
            "timeline_validation": {
                "valid": validation.valid,
                "errors": validation.errors,
                "warnings": validation.warnings,
            },
        }

    def _node_quality_critic(self, state: dict[str, Any]) -> dict[str, Any]:
        brief = CreativeBrief(**state["brief"])
        draft_dict = state["draft"]
        val_info = state["timeline_validation"]
        shots = [StoryboardShot(**s) for s in state["shots"]]

        issues: list[str] = []
        suggestions: list[str] = []

        # 1) Schema & track integrity
        schema_score = 1.0 if val_info["valid"] else 0.0
        if not val_info["valid"]:
            issues.extend(val_info["errors"])
            suggestions.append("Repair overlapping or overflowing tracks.")

        # 2) Target duration adherence (within +-25%)
        total_ms = int(draft_dict["total_duration_ms"])
        delta_ratio = abs(total_ms - brief.target_duration_ms) / max(1, brief.target_duration_ms)
        duration_score = max(0.0, round(1.0 - delta_ratio, 3))
        if delta_ratio > 0.25:
            issues.append(
                f"Total duration {total_ms}ms deviates from target {brief.target_duration_ms}ms ({delta_ratio:.0%})."
            )
            suggestions.append("Tighten shot durations and shorten narration copy to match target duration.")

        # 3) Forbidden-pattern compliance
        forbidden_hits = []
        for s in shots:
            for pat in brief.forbidden_patterns:
                if pat and pat in s.narration:
                    forbidden_hits.append(f"{s.shot_id} contains forbidden '{pat}'")
        compliance_score = 1.0 if not forbidden_hits else 0.0
        if forbidden_hits:
            issues.extend(forbidden_hits)
            suggestions.append("Run caption sanitization to strip all forbidden patterns.")

        # 4) Multimodal coverage (frames + assets + voiceover when required)
        assets_covered = sum(1 for s in shots if s.asset_id and s.generated_frame_path)
        vo_covered = sum(1 for s in shots if (not brief.require_voiceover) or bool(s.voiceover_path))
        coverage_score = round((assets_covered + vo_covered) / max(1, 2 * len(shots)), 3)
        if coverage_score < 1.0:
            issues.append("One or more shots are missing multimodal assets or voiceover.")
            suggestions.append("Re-run asset scouting and voiceover synthesis for incomplete shots.")

        overall = round(
            0.35 * schema_score + 0.30 * duration_score + 0.20 * compliance_score + 0.15 * coverage_score,
            3,
        )
        passed = len(issues) == 0 and overall >= 0.80
        feedback = CriticFeedback(
            passed=passed,
            overall_score=overall,
            issues=issues,
            suggestions=suggestions,
            subscores={
                "schema": schema_score,
                "duration": duration_score,
                "compliance": compliance_score,
                "coverage": coverage_score,
            },
        )
        replan_count = int(state.get("replan_count", 0))
        if not passed and replan_count < self.max_replans:
            replan_count += 1

        return {
            "critic_feedback": feedback.to_dict(),
            "replan_count": replan_count,
            "critic_passed": passed,
        }

    def _route_after_critic(self, state: dict[str, Any]) -> str:
        passed = bool(state.get("critic_passed"))
        replan_count = int(state.get("replan_count", 0))
        # Note: replan_count was incremented inside quality_critic when triggering a retry
        if not passed and replan_count <= self.max_replans and len(state.get("critic_feedback", {}).get("issues", [])) > 0:
            # Check how many times script_planner has actually executed
            planner_runs = sum(1 for t in state.get("trace", []) if t.get("node") == "script_planner")
            if planner_runs <= self.max_replans:
                return "replan"
        return "export"

    def _node_render_export(self, state: dict[str, Any]) -> dict[str, Any]:
        # Graph completion is not delivery acceptance. Keep rejected candidates for analysis.
        if not state.get("critic_passed") or not state.get("timeline_validation", {}).get("valid"):
            return {"delivery_status": "quality_rejected", "render_artifacts": {}}
        if "review_status" in state:
            latest = (state.get("review_history") or [{}])[-1]
            if (state["review_status"] != "approved" or latest.get("decision") != "approve"
                    or latest.get("draft_version") != state["draft"]["version"]):
                raise ValueError("Reviewed draft cannot be exported without explicit approval of its current version.")
        brief = CreativeBrief(**state["brief"])
        draft_dict = state["draft"]
        tool_calls = list(state.get("tool_calls", []))

        render_resp = self.mcp_client.call_tool(
            "compose_timeline_video",
            {"draft": draft_dict, "render_video": self.render_video},
        )
        tool_calls.append({"tool": "compose_timeline_video", "ok": True, "attempts": render_resp["attempts"]})

        if self.use_memory:
            self.long_term_memory.record_episode(
                user_id=brief.user_id,
                draft_id=draft_dict["draft_id"],
                theme=brief.theme,
                summary=f"{brief.raw_prompt} -> {draft_dict['aspect_ratio']} {draft_dict['total_duration_ms']}ms",
                metadata={"critic_score": state.get("critic_feedback", {}).get("overall_score")},
            )

        result = {"render_artifacts": render_resp["result"], "tool_calls": tool_calls, "delivery_status": "delivered"}
        if state.get("last_refinement"):
            refinement = copy.deepcopy(state["last_refinement"])
            history = copy.deepcopy(state.get("refinement_history", []))
            if refinement.get("to_version") == draft_dict["version"]:
                refinement["export_recomposed"] = True
                for entry in history:
                    if entry.get("to_version") == draft_dict["version"]:
                        entry["export_recomposed"] = True
                result.update(last_refinement=refinement, refinement_history=history)
        return result
