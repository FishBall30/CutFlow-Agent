"""Clean-SHA Day3 evidence: full tests, durable review and final offline pass^3.

No external model call. --allow-dirty/--skip-* are explicitly labelled development
options; formal evidence requires a clean checkout and both validation suites.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cutflow_agent.evaluator import run_ablation_benchmark
from cutflow_agent.state_graph import SQLiteCheckpointer

TZ = timezone(timedelta(hours=8))


def dump(path, payload):
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def read_state(workspace, tid):
    store = SQLiteCheckpointer(workspace / "checkpoints.db")
    try:
        record = store.load_latest(tid)
        if record is None:
            raise AssertionError("Missing persisted review checkpoint")
        return record
    finally:
        store.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_hashes():
    """Include additions/deletions as well as content changes in the run identity."""
    paths = [ROOT / "requirements-repro.txt", ROOT / "pyproject.toml"]
    for directory in ("src", "tests", "scripts"):
        paths.extend((ROOT / directory).rglob("*.py"))
    return {path.relative_to(ROOT).as_posix(): digest(path) for path in sorted(paths)}


def json_documents(text):
    documents, remaining = [], text.lstrip()
    while remaining:
        value, consumed = json.JSONDecoder().raw_decode(remaining)
        documents.append(value)
        remaining = remaining[consumed:].lstrip()
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="New evidence directory, including an external directory")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--skip-ablation", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O/PYTHONOPTIMIZE so acceptance assertions remain active")
    dirty = git("status", "--porcelain")
    if dirty and not args.allow_dirty:
        parser.error("Commit implementation first; --allow-dirty labels development evidence")
    if (args.skip_tests or args.skip_ablation) and not args.allow_dirty:
        parser.error("Skipped checks are development only; use --allow-dirty explicitly")
    now = datetime.now(TZ)
    run_id = now.strftime("%Y%m%dT%H%M%S%f%z") + "-day3-acceptance"
    out = Path(args.out).resolve() if args.out else ROOT / "reports/runs" / run_id
    out.mkdir(parents=True, exist_ok=False)
    workspace = ROOT / "artifacts" / run_id
    meta = {"started_at": now.isoformat(), "code_sha": git("rev-parse", "HEAD"),
        "source_hashes": source_hashes(),
        "clean_before_run": not dirty, "status_before_run": dirty, "status": "running",
        "python": sys.version, "platform": platform.platform(), "external_llm_tested": False,
        "pytest_skipped": args.skip_tests, "ablation_skipped": args.skip_ablation,
        "development_mode": args.allow_dirty, "cases": [], "workspace": str(workspace),
        "media_backend": "Pillow cards, synthetic test tones, silent OpenCV AVI"}
    dump(out / "run.json", meta)
    env = os.environ.copy()
    env.update(PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
    for name in ("OPENAI_API_KEY", "ARK_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "PYTHONOPTIMIZE"):
        env.pop(name, None)
    kept = {}

    def capture(name, command, cwd=ROOT, expected=0, timeout=180):
        case = {"name": name, "command": command, "expected_exit": expected}
        meta["cases"].append(case)
        started = time.perf_counter()
        try:
            proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                                  encoding="utf-8", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            for label, value in (("stdout", exc.stdout), ("stderr", exc.stderr)):
                if isinstance(value, bytes):
                    value = value.decode("utf-8", "replace")
                (out / f"{name}.{label}.txt").write_text(value or "", encoding="utf-8")
            case["timeout"] = True
            raise
        (out / f"{name}.stdout.txt").write_text(proc.stdout, encoding="utf-8")
        (out / f"{name}.stderr.txt").write_text(proc.stderr, encoding="utf-8")
        case.update(exit_code=proc.returncode, elapsed_ms=round((time.perf_counter() - started) * 1000, 3))
        if proc.returncode != expected:
            raise AssertionError(f"{name}: exit {proc.returncode}, expected {expected}")
        return proc

    def snapshot(name, state):
        for path, original_hash in kept.items():
            assert digest(path) == original_hash, "Earlier revision media/export was overwritten"
        paths = [s[k] for s in state["shots"] for k in ("generated_frame_path", "voiceover_path") if s.get(k)]
        paths += [p for key, p in state.get("render_artifacts", {}).items() if key.endswith("_path") and p]
        manifest = []
        for path in paths:
            kept[str(path)] = digest(path)
            manifest.append({"path": str(Path(path).relative_to(workspace)), "sha256": kept[str(path)],
                             "bytes": Path(path).stat().st_size})
        dump(out / f"{name}.artifacts.json", manifest)
        normalized = json.dumps(state, ensure_ascii=False, indent=2).replace(
            str(workspace).replace("\\", "\\\\"), "<workspace>")
        (out / f"{name}.state.json").write_text(normalized, encoding="utf-8")

    try:
        freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, check=True)
        (out / "environment.txt").write_text(freeze.stdout, encoding="utf-8")
        if not args.skip_tests:
            capture("pytest", [sys.executable, "-m", "pytest", "-v"], timeout=300)
            meta["pytest_exit_code"] = 0
        demo = [sys.executable, str(ROOT / "scripts/demo_hitl_cli.py"), "--workspace", str(workspace)]
        initial = capture("01_pause", [*demo, "--pause-only"])
        paused = json_documents(initial.stdout)[-1]
        tid = paused["thread_id"]
        assert paused["status"] == "paused" and paused["version"] == 1
        assert read_state(workspace, tid).state["review_status"] == "pending"
        assert not (workspace / "renders").exists()
        with tempfile.TemporaryDirectory(prefix="cutflow-review-cwd-") as another_cwd:
            def review(name, *flags, expected=0):
                proc = capture(name, [*demo, "--thread-id", tid, *flags], another_cwd, expected)
                return json_documents(proc.stdout)[-1] if expected == 0 else json_documents(proc.stderr)[-1]
            approved = review("02_approve_v1", "--decision", "approve", "--expected-version", "1")
            assert approved["status"] == "completed"
            original = read_state(workspace, tid).state
            old_id = original["draft"]["draft_id"]
            snapshot("02_approve_v1", original)
            caption = "海风轻轻吹过"
            candidate = review("03_edit_and_pause", "--instruction", f"把第1个镜头文案改为「{caption}」",
                               "--expected-version", "1", "--pause-only")
            assert candidate["status"] == "paused" and candidate["version"] == 2
            edited = read_state(workspace, tid).state
            assert edited["review_status"] == "pending" and not edited["last_refinement"]["export_recomposed"]
            assert edited["shots"][0]["narration"] == caption
            assert edited["last_refinement"]["regenerated_frames"] == [original["shots"][0]["shot_id"]]
            assert edited["last_refinement"]["regenerated_audio"] == [original["shots"][0]["shot_id"]]
            assert edited["shots"][1:] == original["shots"][1:]
            assert not (workspace / "renders" / old_id / "v2").exists()
            snapshot("03_edit_and_pause", edited)
            rejected = review("04_reject_v2", "--decision", "reject", "--expected-version", "2")
            assert rejected["status"] == "rejected"
            assert read_state(workspace, tid).state["review_status"] == "rejected"
            direct_resume = """import sys,json
from cutflow_agent.workflow import CutFlowOrchestrator
a=CutFlowOrchestrator(sys.argv[1])
try:
    try:
        a.resume(sys.argv[2])
    except ValueError as exc:
        assert 'rejected' in str(exc)
        print(json.dumps({'status':'expected_rejection','error_type':type(exc).__name__}))
    else:
        raise AssertionError('Bare resume bypassed human rejection')
finally:
    a.long_term_memory.close(); a.checkpointer.close()
"""
            capture("05_bare_resume_blocked", [sys.executable, "-c", direct_resume, str(workspace), tid], another_cwd)
            final_caption = "海风掠过窗边"
            pending = review("06_revise_rejected_draft", "--instruction", f"把第1个镜头文案改为「{final_caption}」",
                             "--expected-version", "2", "--pause-only")
            assert pending["version"] == 3 and pending["status"] == "paused"
            before = read_state(workspace, tid)
            stale = review("07_stale_approval_rejected", "--decision", "approve", "--expected-version", "2", expected=1)
            assert stale["status"] == "failed" and "Stale" in stale["error"]["message"]
            assert read_state(workspace, tid) == before
            final = review("08_approve_v3", "--decision", "approve", "--expected-version", "3")
            assert final["status"] == "completed" and final["version"] == 3
        state = read_state(workspace, tid).state
        assert state["draft"]["draft_id"] == old_id
        assert state["critic_passed"] and state["timeline_validation"]["valid"]
        assert [r["decision"] for r in state["review_history"]] == ["approve", "reject", "approve"]
        snapshot("08_approve_v3", state)
        artifacts = state["render_artifacts"]
        assert json.loads(Path(artifacts["draft_json_path"]).read_text(encoding="utf-8")) == state["draft"]
        assert final_caption in Path(artifacts["srt_path"]).read_text(encoding="utf-8")
        from PIL import Image
        for shot in state["shots"]:
            with Image.open(shot["generated_frame_path"]) as frame:
                assert frame.info["narration"] == shot["narration"]
                frame.verify()
            with wave.open(shot["voiceover_path"]) as audio:
                assert audio.getframerate() == 16000 and audio.getnchannels() == 1 and audio.getsampwidth() == 2
                assert abs(audio.getnframes() / 16 - shot["voiceover_duration_ms"]) <= 1
        assert digest(state["shots"][0]["voiceover_path"]) != digest(original["shots"][0]["voiceover_path"])
        import cv2
        cap = cv2.VideoCapture(artifacts["preview_video_path"])
        try:
            assert cap.isOpened()
            count, fps = 0, cap.get(cv2.CAP_PROP_FPS)
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                count += 1
        finally:
            cap.release()
        assert count == artifacts["video_frames_written"] and count > 0
        assert fps > 0 and abs(count / fps * 1000 - state["draft"]["total_duration_ms"]) <= len(state["shots"]) * 1000 / fps
        with wave.open(artifacts["master_audio_path"]) as audio:
            audio_ms = audio.getnframes() / audio.getframerate() * 1000
        assert abs(audio_ms - state["draft"]["total_duration_ms"]) <= 1
        media = {"decoded_avi_frames": count, "avi_fps": fps, "master_audio_ms": audio_ms,
                 "png_count": len(state["shots"]), "subtitle_matches_final_caption": True,
                 "prior_revision_hashes_unchanged": True, "tracked_artifact_hashes": len(kept)}
        dump(out / "media_decode.json", media)
        if not args.skip_ablation:
            benchmark = run_ablation_benchmark(k_trials=3, render_video=False)
            assert benchmark["scenarios_count"] == 16 and benchmark["k_trials"] == 3
            dump(out / "final_ablation.json", benchmark)
            meta["ablation_summary"] = benchmark["summary"]
        meta.update(status="passed", thread_id=tid, review_history=state["review_history"],
                    media_verification=media, final_artifacts=artifacts)
    except BaseException as exc:
        meta.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        integrity_error = None
        try:
            meta["code_sha_after_run"] = git("rev-parse", "HEAD")
            meta["source_hashes_after_run"] = source_hashes()
            meta["code_sha_unchanged"] = meta["code_sha_after_run"] == meta["code_sha"]
            meta["source_hashes_unchanged"] = meta["source_hashes_after_run"] == meta["source_hashes"]
            if not meta["code_sha_unchanged"] or not meta["source_hashes_unchanged"]:
                raise RuntimeError("Code HEAD or source/configuration hashes changed during acceptance.")
        except Exception as exc:
            integrity_error = exc
            meta["integrity_error"] = f"{type(exc).__name__}: {exc}"
        # Keep an original test failure visible; integrity failure alone must also fail the run.
        was_passed = meta["status"] == "passed"
        if integrity_error is not None:
            meta["status"] = "failed"
            if was_passed:
                meta["error"] = meta["integrity_error"]
        meta["finished_at"] = datetime.now(TZ).isoformat()
        dump(out / "run.json", meta)
        if integrity_error is not None and was_passed:
            raise RuntimeError(meta["integrity_error"]) from integrity_error
    print(json.dumps({"status": meta["status"], "report": str(out), "cases": len(meta["cases"])}))


if __name__ == "__main__":
    main()
