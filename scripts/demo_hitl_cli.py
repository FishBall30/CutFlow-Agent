"""Pause before export, edit through validated refinement, then resume.

Use --pause-only followed by --thread-id in a second process to demonstrate recovery.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cutflow_agent.workflow import CutFlowOrchestrator


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="artifacts/hitl_demo")
    parser.add_argument("--prompt", default="12秒海边日落旅行，不要感叹号")
    parser.add_argument("--thread-id")
    parser.add_argument("--instruction", help='Example: 把第1个镜头文案改为「海风轻轻吹过」')
    parser.add_argument("--pause-only", action="store_true")
    parser.add_argument("--no-video", action="store_true")
    args = parser.parse_args()
    orch = CutFlowOrchestrator(Path(args.workspace), render_video=not args.no_video)
    try:
        if args.thread_id:
            saved = orch.checkpointer.load_latest(args.thread_id)
            if saved is None or saved.status != "paused" or saved.next_node != "render_export":
                raise ValueError("Thread must be paused before render_export.")
            tid, state = args.thread_id, saved.state
        else:
            result = orch.run(args.prompt, interrupt_before={"render_export"}, seed=7)
            tid, state = result.thread_id, result.state
        print(json.dumps({"thread_id": tid, "status": "paused", "version": state["draft"]["version"],
                          "shots": [{"order": s["order"], "duration_ms": s["duration_ms"],
                                     "narration": s["narration"]} for s in state["shots"]]}, ensure_ascii=False))
        if args.pause_only:
            return 0
        instruction = args.instruction
        if instruction is None:
            instruction = input("输入修改指令，或回车批准原稿：").strip()
        if instruction:
            orch.refine(tid, instruction, interrupt_before={"render_export"})
        result = orch.resume(tid)
        print(json.dumps({"thread_id": tid, "status": result.status, "version": result.state["draft"]["version"],
                          "refinement": result.state.get("last_refinement"),
                          "render_artifacts": result.state.get("render_artifacts")}, ensure_ascii=False, indent=2))
        return 0 if result.status == "completed" else 1
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


if __name__ == "__main__":
    raise SystemExit(main())
