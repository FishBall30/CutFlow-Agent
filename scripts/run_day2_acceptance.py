"""Day2 evidence: independent CLI processes, local edits and immutable old drafts.

This exercises the deterministic local planner and media backend, not a neural
model. Run from a clean checkout; --allow-dirty is for labelled development runs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cutflow_agent.state_graph import SQLiteCheckpointer

TZ = timezone(timedelta(hours=8))


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(workspace, thread_id):
    store = SQLiteCheckpointer(workspace / "checkpoints.db")
    try:
        record = store.load_latest(thread_id)
        if record is None:
            raise AssertionError("CLI did not save its checkpoint")
        return record
    finally:
        store.close()


def media_hashes(state):
    paths = [s[k] for s in state["shots"] for k in ("generated_frame_path", "voiceover_path") if s.get(k)]
    paths += [v for k, v in state["render_artifacts"].items() if k.endswith("_path") and v]
    return {str(p): file_hash(p) for p in paths}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="New evidence directory; never overwrites an earlier run")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--skip-tests", action="store_true", help="Development only; recorded as skipped")
    args = parser.parse_args()
    status = git("status", "--porcelain")
    if status and not args.allow_dirty:
        parser.error("Commit implementation first, or use --allow-dirty for development evidence")
    now = datetime.now(TZ)
    run_id = now.strftime("%Y%m%dT%H%M%S%f%z") + "-day2-acceptance"
    out = Path(args.out).resolve() if args.out else ROOT / "reports/runs" / run_id
    out.mkdir(parents=True, exist_ok=False)
    workspace = ROOT / "artifacts" / run_id / "workspace"
    meta = {"started_at": now.isoformat(), "code_sha": git("rev-parse", "HEAD"),
            "clean_before_run": not status, "status_before_run": status,
            "python": sys.version, "platform": platform.platform(), "status": "running",
            "external_llm_tested": False, "pytest_skipped": args.skip_tests,
            "media_backend": "Pillow cards, synthetic test tones, silent OpenCV AVI",
            "cases": [], "workspace": str(workspace.relative_to(ROOT))}
    dump(out / "run.json", meta)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src")
    for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "ARK_API_KEY", "DEEPSEEK_API_KEY"):
        env.pop(key, None)
    preserved = {}

    def run_cli(name, arguments, cwd, expected_success=True):
        command = [sys.executable, "-m", "cutflow_agent.cli", *arguments]
        start = time.perf_counter()
        result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                                text=True, encoding="utf-8", timeout=180)
        # Store exact synthetic outputs; workspace has no personal inputs or secrets.
        (out / f"{name}.stdout.json").write_text(result.stdout, encoding="utf-8")
        (out / f"{name}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        case = {"name": name, "command": ["python", *command[1:]],
                "cwd_kind": "repository" if Path(cwd) == ROOT else "different_working_directory",
                "exit_code": result.returncode, "expected_success": expected_success,
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 3)}
        meta["cases"].append(case)
        if (result.returncode == 0) != expected_success:
            raise AssertionError(f"{name}: unexpected CLI exit {result.returncode}")
        payload = json.loads(result.stdout if expected_success else result.stderr)
        case["cli_status"] = payload["status"]
        return payload

    def snapshot(name, state):
        hashes = media_hashes(state)
        for path, old_hash in preserved.items():
            assert file_hash(path) == old_hash, "An earlier revision artifact was overwritten"
        preserved.update(hashes)
        normalized = json.dumps(state, ensure_ascii=False).replace(str(workspace).replace("\\", "\\\\"), "<workspace>")
        (out / f"{name}.state.json").write_text(normalized, encoding="utf-8")
        dump(out / f"{name}.artifacts.json", [{"path": str(Path(p).relative_to(workspace)),
              "bytes": Path(p).stat().st_size, "sha256": h} for p, h in hashes.items()])

    try:
        freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, check=True)
        (out / "environment.txt").write_text(freeze.stdout, encoding="utf-8")
        if not args.skip_tests:
            tests = subprocess.run([sys.executable, "-m", "pytest", "-v"], cwd=ROOT, env=env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=300)
            (out / "pytest_stdout.txt").write_text(tests.stdout + tests.stderr, encoding="utf-8")
            meta["pytest_exit_code"] = tests.returncode
            if tests.returncode:
                raise AssertionError("Full test suite failed; inspect pytest_stdout.txt")
        first = run_cli("01_generate", ["run", "--workspace", str(workspace.relative_to(ROOT)),
                         "--prompt", "12秒海边旅行"], ROOT)
        thread_id = first["thread_id"]
        initial = load(workspace, thread_id).state
        assert first["status"] == "completed" and initial["draft"]["version"] == 1
        draft_id = initial["draft"]["draft_id"]
        snapshot("01_generate", initial)

        with tempfile.TemporaryDirectory(prefix="cutflow-different-cwd-") as other_cwd:
            def edit(name, instruction, version, succeeds=True):
                return run_cli(name, ["refine", "--workspace", str(workspace), "--thread-id", thread_id,
                    "--instruction", instruction, "--expected-version", str(version)], other_cwd, succeeds)

            edit("02_local_combined", "把第2个镜头改短到2秒，语气更活泼", 1)
            revised = load(workspace, thread_id).state
            assert revised["draft"]["version"] == 2
            assert revised["draft"]["tracks"][0]["clips"][1]["duration_ms"] == 2000
            assert all(revised["shots"][i] == s for i, s in enumerate(initial["shots"]) if i != 1)
            target = initial["shots"][1]["shot_id"]
            assert revised["last_refinement"]["regenerated_frames"] == [target]
            assert set(revised["last_refinement"]["regenerated_audio"]) <= {target}
            assert revised["shots"][1]["mood"] == "energetic"
            snapshot("02_local_combined", revised)

            for name, instruction, version in [
                ("03_stale_version_rejected", "改用16:9横屏", 1),
                ("04_unsupported_rejected", "删除所有素材", 2),
            ]:
                before = load(workspace, thread_id)
                paths_before = sorted(str(p.relative_to(workspace)) for p in workspace.rglob("*") if p.is_file())
                edit(name, instruction, version, False)
                after = load(workspace, thread_id)
                assert after.state == before.state and after.created_at == before.created_at
                assert paths_before == sorted(str(p.relative_to(workspace)) for p in workspace.rglob("*") if p.is_file())
                meta["cases"][-1]["checkpoint_and_file_inventory_unchanged"] = True

            edit("05_remove_exclamation", "去掉所有感叹号", 2)
            cleaned = load(workspace, thread_id).state
            assert cleaned["draft"]["version"] == 3
            assert all("!" not in s["narration"] and "！" not in s["narration"] for s in cleaned["shots"])
            snapshot("05_remove_exclamation", cleaned)

            edit("06_landscape", "改用16:9横屏", 3)
            landscape = load(workspace, thread_id).state
            assert landscape["draft"]["version"] == 4
            assert landscape["draft"]["canvas"] == {"width": 1280, "height": 720}
            assert landscape["last_refinement"]["regenerated_audio"] == []
            assert len(landscape["last_refinement"]["regenerated_frames"]) == len(initial["shots"])
            assert all(s["voiceover_path"] == old["voiceover_path"] for old, s in zip(cleaned["shots"], landscape["shots"]))
            snapshot("06_landscape", landscape)
            assert landscape["draft"]["draft_id"] == draft_id
            assert landscape["critic_passed"] and landscape["timeline_validation"]["valid"]
            meta.update(status="passed", thread_id=thread_id, versions=[1, 2, 3, 4],
                        local_edit=revised["last_refinement"], landscape_edit=landscape["last_refinement"],
                        old_artifact_hashes_preserved=len(preserved),
                        independent_cli_processes=len(meta["cases"]),
                        final_artifacts=landscape["render_artifacts"])
    except Exception as exc:
        meta.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        meta["finished_at"] = datetime.now(TZ).isoformat()
        dump(out / "run.json", meta)
    print(json.dumps({"status": meta["status"], "report": str(out), "cases": len(meta["cases"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
