"""Command-line entry point for CutFlow-Agent.

Subcommands:
- `run`:        Execute the multi-agent creative workflow and export video/audio/SRT/draft JSON
- `refine`:     Load a checkpoint and apply a version-checked local draft edit
- `eval`:       Run the 16-scenario tau-bench-style pass^k ablation benchmark
- `mcp-server`: Launch the JSON-RPC 2.0 MCP server over stdio
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from .evaluator import run_ablation_benchmark
from .llm_client import DeterministicCreativePlanner, OpenAICompatibleLLMClient
from .mcp_protocol import build_creative_mcp_server
from .workflow import CutFlowOrchestrator


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cutflow", description="CutFlow-Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run creative editing workflow on a prompt")
    run_p.add_argument("--prompt", required=True, help="User creative editing request")
    run_p.add_argument("--user-id", default="creator_demo")
    run_p.add_argument("--workspace", default="./artifacts/demo_run")
    run_p.add_argument("--use-live-llm", action="store_true", help="Use OPENAI_API_KEY / ARK_API_KEY")
    run_p.add_argument("--no-video", action="store_true", help="Skip AVI preview rendering")

    refine_p = sub.add_parser("refine", help="Refine a saved draft without rerunning its planner")
    refine_p.add_argument("--workspace", required=True)
    refine_p.add_argument("--thread-id", required=True)
    refine_p.add_argument("--instruction", required=True)
    refine_p.add_argument("--expected-version", type=int, help="Reject edits from a stale draft version")
    refine_p.add_argument("--no-video", action="store_true", help="Skip AVI preview rendering")

    eval_p = sub.add_parser("eval", help="Run 16-scenario ablation benchmark (pass@1 & pass^k)")
    eval_p.add_argument("--k-trials", type=int, default=3)
    eval_p.add_argument("--out", default="", help="Optional path to save JSON report")

    mcp_p = sub.add_parser("mcp-server", help="Start JSON-RPC 2.0 MCP server over stdio")
    mcp_p.add_argument("--workspace", default="./artifacts/mcp_server")

    args = parser.parse_args(argv)

    if args.command in {"run", "refine"}:
        orch = None
        thread_id = f"thread_{uuid.uuid4().hex[:10]}" if args.command == "run" else args.thread_id
        try:
            planner = (OpenAICompatibleLLMClient() if args.command == "run" and args.use_live_llm
                       else DeterministicCreativePlanner())
            orch = CutFlowOrchestrator(Path(args.workspace), planner=planner, render_video=not args.no_video)
            if args.command == "run":
                res = orch.run(args.prompt, user_id=args.user_id, thread_id=thread_id)
            else:
                res = orch.refine(thread_id, args.instruction, expected_version=args.expected_version)
            output = {
                "thread_id": res.thread_id,
                "status": res.status,
                "review_status": res.state.get("review_status"),
                "steps_executed": res.steps_executed,
                "draft_id": res.state.get("draft", {}).get("draft_id"),
                "draft_version": res.state.get("draft", {}).get("version"),
                "last_refinement": res.state.get("last_refinement"),
                "critic_feedback": res.state.get("critic_feedback"),
                "timeline_validation": res.state.get("timeline_validation"),
                "render_artifacts": res.state.get("render_artifacts"),
                "planner_calls": res.state.get("planner_calls", []),
            }
            accepted = res.status == "completed" or (res.status == "paused" and res.state.get("review_status") == "pending")
            print(json.dumps(output, ensure_ascii=False, indent=2), file=sys.stdout if accepted else sys.stderr)
            return 0 if accepted else 1
        except Exception as exc:
            record = orch.checkpointer.load_latest(thread_id) if orch and thread_id else None
            print(json.dumps({"thread_id": thread_id, "status": "failed",
                "checkpoint_status": record.status if record else None,
                "draft_version": record.state.get("draft", {}).get("version") if record else None,
                "error": {"type": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
            return 1
        finally:
            if orch is not None:
                try:
                    orch.long_term_memory.close()
                finally:
                    orch.checkpointer.close()

    if args.command == "eval":
        report = run_ablation_benchmark(k_trials=args.k_trials, render_video=False)
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(payload, encoding="utf-8")
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        return 0

    if args.command == "mcp-server":  # pragma: no cover
        server = build_creative_mcp_server(Path(args.workspace))
        server.serve_stdio()
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
