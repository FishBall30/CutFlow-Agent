"""Record actual tests, incremental edit metrics and offline pass^3 at a clean SHA."""
from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cutflow_agent.evaluator import run_ablation_benchmark
from cutflow_agent.workflow import CutFlowOrchestrator


def main() -> int:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()
    if dirty:
        raise RuntimeError("Commit implementation before evidence capture; working tree must be clean.")
    now = datetime.now(timezone(timedelta(hours=8)))
    run_id = now.strftime("%Y%m%dT%H%M%S%f%z") + "-refinement"
    out = ROOT / "reports" / "runs" / run_id
    out.mkdir(parents=True)
    result = subprocess.run([sys.executable, "-m", "pytest", "-v"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    (out / "pytest_stdout.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        (out / "run.json").write_text(json.dumps({"git_sha": sha, "status": "test_failed", "pytest_exit_code": result.returncode}), encoding="utf-8")
        return result.returncode
    workspace = ROOT / "artifacts" / run_id
    orch = CutFlowOrchestrator(workspace, render_video=True)
    try:
        initial = orch.run("12秒海边旅行，不要感叹号", seed=10)
        before = initial.state["shots"]
        originals = {s["generated_frame_path"]: hashlib.sha256(Path(s["generated_frame_path"]).read_bytes()).hexdigest() for s in before}
        started = time.perf_counter()
        edited = orch.refine(initial.thread_id, "把第2个镜头改短到2秒", expected_version=1)
        edit_ms = (time.perf_counter() - started) * 1000
        assert edited.state["draft"]["tracks"][0]["clips"][1]["duration_ms"] == 2000
        assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in originals.items())
        edit_stats = edited.state["last_refinement"]
        old_count = len(before)
        stats = {**edit_stats, "shot_count": old_count, "elapsed_ms": round(edit_ms, 3),
                 "asset_calls_full_rebuild": old_count * 2,
                 "asset_calls_refinement": len(edit_stats["regenerated_frames"]) + len(edit_stats["regenerated_audio"]),
                 "original_frame_hashes_unchanged": True,
                 "local_artifacts": edited.state["render_artifacts"]}
        stats["asset_call_reduction_ratio"] = 1 - stats["asset_calls_refinement"] / stats["asset_calls_full_rebuild"]
        paused = orch.run("12秒海边旅行，不要感叹号", interrupt_before={"render_export"})
        tid = paused.thread_id
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()
    # Exercise a second interpreter, not just another Python object.
    child = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_hitl_cli.py"), "--workspace", str(workspace),
        "--thread-id", tid, "--instruction", "把第1个镜头文案改为「海风轻轻吹过」", "--pause-only"], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    (out / "hitl_stdout.txt").write_text(child.stdout + child.stderr, encoding="utf-8")
    if child.returncode:
        raise RuntimeError("Fresh-process HITL demonstration failed; inspect captured output.")
    child = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_hitl_cli.py"), "--workspace", str(workspace),
        "--thread-id", tid, "--decision", "approve", "--expected-version", "2"], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    (out / "hitl_approval_stdout.txt").write_text(child.stdout + child.stderr, encoding="utf-8")
    if child.returncode:
        raise RuntimeError("Fresh-process HITL approval failed; inspect captured output.")
    bench = run_ablation_benchmark(k_trials=3, render_video=False)
    (out / "ablation_report.json").write_text(json.dumps(bench, ensure_ascii=False, indent=2), encoding="utf-8")
    metadata = {"run_id": run_id, "timestamp_cst": now.isoformat(), "git_sha": sha, "git_clean_at_start": True,
        "python": platform.python_version(), "platform": platform.platform(), "pytest_exit_code": result.returncode,
        "external_llm_tested": False, "planner": "DeterministicCreativePlanner",
        "media_backend": "Pillow cards + synthetic tone WAV + silent OpenCV AVI",
        "refinement": stats, "fresh_process_hitl_exit_code": child.returncode, "summary": bench["summary"]}
    (out / "run.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_id": run_id, "git_sha": sha, "refinement": stats, "summary": bench["summary"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
