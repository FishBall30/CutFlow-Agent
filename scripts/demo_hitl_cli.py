"""Pause before export, edit through validated refinement, then resume.

Use --pause-only followed by --thread-id in a second process to demonstrate recovery.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cutflow_agent.workflow import CutFlowOrchestrator


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="artifacts/hitl_demo")
    parser.add_argument("--prompt", default="12秒海边日落旅行，不要感叹号")
    parser.add_argument("--thread-id")
    parser.add_argument("--instruction", help='Example: 把第1个镜头文案改为「海风轻轻吹过」')
    parser.add_argument("--pause-only", action="store_true")
    parser.add_argument("--decision", choices=["approve", "reject"], help="Explicit decision on a displayed saved version")
    parser.add_argument("--expected-version", type=int)
    parser.add_argument("--no-video", action="store_true")
    args = parser.parse_args(argv)
    if args.decision and (args.pause_only or args.instruction):
        parser.error("Use --decision separately from --instruction/--pause-only; edit and display before deciding.")
    if args.decision and (not args.thread_id or args.expected_version is None):
        parser.error("--decision requires --thread-id and --expected-version.")
    tid = args.thread_id or f"review_{uuid.uuid4().hex[:10]}"
    orch = None

    def preview(state, status="paused"):
        print(json.dumps({"thread_id": tid, "status": status, "version": state["draft"]["version"],
            "critic_feedback": state.get("critic_feedback"), "review_status": state.get("review_status"),
            "shots": [{"order": s["order"], "duration_ms": s["duration_ms"], "narration": s["narration"],
                       "frame_path": s["generated_frame_path"]} for s in state["shots"]]}, ensure_ascii=False))

    def ask(prompt):
        print(prompt, file=sys.stderr, flush=True)
        return input().strip()

    try:
        orch = CutFlowOrchestrator(Path(args.workspace), render_video=not args.no_video)
        if args.thread_id:
            saved = orch.checkpointer.load_latest(args.thread_id)
            if saved is None:
                raise KeyError("Unknown review thread.")
            completed_edit = saved.status == "completed" and args.instruction is not None
            if not completed_edit and (saved.status != "paused" or saved.next_node != "render_export"):
                raise ValueError("Thread must be paused before export, or supply --instruction to review a completed draft edit.")
            state = saved.state
        else:
            result = orch.run(args.prompt, thread_id=tid, require_review=True, seed=7)
            state = result.state
        if args.expected_version is not None and state["draft"]["version"] != args.expected_version:
            raise ValueError("Stale review version; reload before editing or deciding.")
        if not (args.thread_id and completed_edit):
            state = orch.begin_review(tid, expected_version=state["draft"]["version"]).state
        preview(state, "completed" if args.thread_id and completed_edit else "paused")
        instruction = args.instruction
        decision = args.decision
        if instruction:
            edited = orch.refine(tid, instruction, expected_version=state["draft"]["version"],
                                 interrupt_before={"render_export"}, require_review=True)
            state = edited.state
            preview(state)
        if args.pause_only:
            return 0
        if decision is None:
            decision = ask("审片：approve 批准 / reject 拒绝 / edit 修改 / pause 稍后处理：")
            if decision == "edit":
                instruction = ask("输入修改指令：")
                edited = orch.refine(tid, instruction, expected_version=state["draft"]["version"],
                                     interrupt_before={"render_export"}, require_review=True)
                state = edited.state
                preview(state)
                decision = ask("修改后重新审片：approve 批准 / reject 拒绝 / pause 稍后处理：")
            if decision == "pause":
                return 0
        result = orch.review(tid, decision, expected_version=state["draft"]["version"])
        print(json.dumps({"thread_id": tid, "status": result.status, "version": result.state["draft"]["version"],
                          "refinement": result.state.get("last_refinement"),
                          "review_history": result.state.get("review_history", []),
                          "render_artifacts": result.state.get("render_artifacts")}, ensure_ascii=False, indent=2))
        return 0 if result.status in {"completed", "rejected"} else 1
    except EOFError:
        print(json.dumps({"thread_id": tid, "status": "paused", "reason": "No input received; draft remains unapproved."}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"thread_id": tid, "status": "failed", "error": {"type": type(exc).__name__,
                          "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if orch is not None:
            try:
                orch.long_term_memory.close()
            finally:
                orch.checkpointer.close()


if __name__ == "__main__":
    raise SystemExit(main())
