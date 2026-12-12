"""Cross-process recovery after an approved export fails on corrupt local media.

The deterministic fixture damages only a freshly generated v2 frame, restores its
exact bytes, and resumes in a new process without issuing another review decision.
No external LLM/GPU service is used. Formal runs require clean source and pytest.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import wave

from run_day3_acceptance import ROOT, TZ, digest, dump, git, json_documents, read_state, source_hashes


RESUME_WORKER = """import json,sys
from cutflow_agent.workflow import CutFlowOrchestrator
agent=CutFlowOrchestrator(sys.argv[1])
try:
    result=agent.resume(sys.argv[2])
    print(json.dumps({'status':result.status,'next_node':result.next_node,
        'draft_version':result.state['draft']['version'],
        'review_history':result.state.get('review_history',[])},ensure_ascii=False))
except Exception as exc:
    print(json.dumps({'status':'failed','error':{'type':type(exc).__name__,
        'message':str(exc)}},ensure_ascii=False),file=sys.stderr)
    raise SystemExit(1)
finally:
    agent.long_term_memory.close(); agent.checkpointer.close()
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="New evidence directory; existing directories are never overwritten")
    parser.add_argument("--allow-dirty", action="store_true", help="Label an exploratory development run")
    parser.add_argument("--skip-tests", action="store_true", help="Development only, requires --allow-dirty")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O/PYTHONOPTIMIZE so acceptance checks remain active")
    dirty = git("status", "--porcelain")
    if dirty and not args.allow_dirty:
        parser.error("Commit implementation first; --allow-dirty labels development evidence")
    if args.skip_tests and not args.allow_dirty:
        parser.error("--skip-tests requires --allow-dirty")
    now = datetime.now(TZ)
    run_id = now.strftime("%Y%m%dT%H%M%S%f%z") + "-review-recovery"
    out = Path(args.out).resolve() if args.out else ROOT / "reports/runs" / run_id
    out.mkdir(parents=True, exist_ok=False)
    workspace = ROOT / "artifacts" / run_id
    alternate_cwd = workspace / "alternate-cwd"
    alternate_cwd.mkdir(parents=True, exist_ok=False)
    meta = {"started_at": now.isoformat(), "code_sha": git("rev-parse", "HEAD"),
        "source_hashes": source_hashes(), "status": "running", "clean_before_run": not dirty,
        "status_before_run": dirty, "development_mode": args.allow_dirty,
        "python": sys.version, "platform": platform.platform(), "pytest_skipped": args.skip_tests,
        "external_llm_tested": False, "media_backend": "Pillow cards, synthetic tones, silent OpenCV AVI",
        "workspace": str(workspace), "cases": [],
        "scope": "Sequential OS processes; no process-kill crash, distributed fencing or external exactly-once claim",
        "approval_integrity_limit": "Review binds draft.version, not file hashes. The fixture restores identical bytes; content replacement is not blocked by an approval manifest."}
    dump(out / "run.json", meta)
    env = os.environ.copy()
    env.update(PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
    for key in ("OPENAI_API_KEY", "ARK_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    previous = {}

    def capture(name, command, *, cwd=alternate_cwd, expected=0, timeout=180):
        case = {"name": name, "command": command, "cwd": str(cwd), "expected_exit": expected,
                "started_at": datetime.now(TZ).isoformat()}
        meta["cases"].append(case)
        started = time.perf_counter()
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8")
        case["pid"] = proc.pid
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            case["timeout"] = True
        (out / f"{name}.stdout.txt").write_text(stdout, encoding="utf-8")
        (out / f"{name}.stderr.txt").write_text(stderr, encoding="utf-8")
        case.update(exit_code=proc.returncode, elapsed_ms=round((time.perf_counter() - started) * 1000, 3))
        if case.get("timeout") or proc.returncode != expected:
            raise AssertionError(f"{name}: exit {proc.returncode}, expected {expected}; timeout={case.get('timeout', False)}")
        return stdout if expected == 0 else stderr

    def assert_previous():
        assert previous, "The v1 preservation check must contain actual files"
        for path, checksum in previous.items():
            assert digest(path) == checksum, f"Earlier version changed: {path}"

    def snapshot(name, tid):
        record = read_state(workspace, tid)
        encoded = json.dumps(asdict(record), ensure_ascii=False, indent=2).replace(
            str(workspace).replace("\\", "\\\\"), "<workspace>")
        (out / f"{name}.checkpoint.json").write_text(encoded, encoding="utf-8")
        return record

    try:
        capture("environment", [sys.executable, "-m", "pip", "freeze"], cwd=ROOT)
        if not args.skip_tests:
            capture("pytest", [sys.executable, "-m", "pytest", "-v"], cwd=ROOT, timeout=300)
            meta["pytest_exit_code"] = 0
        demo = [sys.executable, str(ROOT / "scripts/demo_hitl_cli.py"), "--workspace", str(workspace)]
        paused = json_documents(capture("01_pause_v1", [*demo, "--pause-only"]))[-1]
        tid = paused["thread_id"]
        assert paused["status"] == "paused" and paused["version"] == 1
        snapshot("01_pause_v1", tid)

        def review(name, *flags, expected=0):
            return json_documents(capture(name, [*demo, "--thread-id", tid, *flags], expected=expected))[-1]

        approved = review("02_approve_v1", "--decision", "approve", "--expected-version", "1")
        assert approved["status"] == "completed"
        original = snapshot("02_approve_v1", tid).state
        draft_id = original["draft"]["draft_id"]
        for shot in original["shots"]:
            for key in ("generated_frame_path", "voiceover_path"):
                previous[shot[key]] = digest(shot[key])
        for key, path in original["render_artifacts"].items():
            if key.endswith("_path") and path:
                previous[path] = digest(path)
        dump(out / "v1_artifact_hashes.json", [
            {"path": str(Path(path).relative_to(workspace)), "sha256": checksum}
            for path, checksum in previous.items()])

        edited = review("03_edit_v2", "--instruction", "把第1个镜头文案改为「海风轻轻吹过」",
                        "--expected-version", "1", "--pause-only")
        assert edited["status"] == "paused" and edited["version"] == 2
        pending = snapshot("03_edit_v2", tid).state
        assert pending["review_status"] == "pending" and not pending["last_refinement"]["export_recomposed"]
        assert pending["shots"][1:] == original["shots"][1:]
        source = Path(pending["shots"][0]["generated_frame_path"])
        assert source.is_relative_to(workspace) and str(source) not in previous
        original_bytes = source.read_bytes()
        original_hash = digest(source)
        fault = {"kind": "corrupt_png", "path": str(source.relative_to(workspace)),
                 "sequence": "Corrupt pending v2 asset, persist explicit v2 approval, fail export, restore identical bytes, resume",
                 "original_sha256": original_hash, "original_bytes": len(original_bytes)}
        source.write_bytes(b"intentional local corrupt PNG fixture")
        fault["corrupt_sha256"] = digest(source)
        assert fault["corrupt_sha256"] != original_hash
        try:
            from PIL import Image, UnidentifiedImageError
            try:
                with Image.open(source) as image:
                    image.verify()
            except UnidentifiedImageError as exc:
                fault["independent_decode_error"] = type(exc).__name__
            else:
                raise AssertionError("Fault injection did not corrupt the PNG")
            failed = review("04_approve_v2_export_fails", "--decision", "approve", "--expected-version", "2", expected=1)
            assert failed["status"] == "failed"
            error = failed["error"]
            assert error["type"] == "RuntimeError"
            assert "compose_timeline_video" in error["message"] and "cannot identify image file" in error["message"]
            assert source.name in error["message"]
            failed_record = snapshot("04_approve_v2_export_fails", tid)
            state = failed_record.state
            assert failed_record.status == "failed" and failed_record.next_node == "render_export"
            assert state["review_status"] == "approved" and state["draft"]["version"] == 2
            assert [(d["decision"], d["draft_version"]) for d in state["review_history"]] == [("approve", 1), ("approve", 2)]
            assert state["trace"][-1]["node"] == "render_export" and state["trace"][-1]["status"].startswith("error:")
            assert not state.get("render_artifacts") and not state["last_refinement"]["export_recomposed"]
            assert not list((workspace / "renders" / draft_id / "v2").glob("*.avi"))
            assert_previous()
            fault.update(expected_error=error, failed_checkpoint_status=failed_record.status,
                         approved_version=2, approval_count_before_recovery=len(state["review_history"]))
        finally:
            source.write_bytes(original_bytes)
            fault["restored_sha256"] = digest(source)
            dump(out / "fault_injection.json", fault)
        assert digest(source) == original_hash

        resumed = json_documents(capture("05_resume_v2_new_process",
            [sys.executable, "-c", RESUME_WORKER, str(workspace), tid]))[-1]
        assert resumed["status"] == "completed" and resumed["draft_version"] == 2
        recovered = snapshot("05_resume_v2_new_process", tid)
        assert recovered.status == "completed" and recovered.state["delivery_status"] == "delivered"
        assert recovered.state["draft"] == failed_record.state["draft"]
        assert recovered.state["review_history"] == failed_record.state["review_history"]
        assert recovered.state["last_refinement"]["export_recomposed"]
        assert recovered.state["trace"][:-1] == failed_record.state["trace"]
        assert recovered.state["trace"][-1]["node"] == "render_export"
        assert_previous()
        artifacts = recovered.state["render_artifacts"]
        import cv2
        cap = cv2.VideoCapture(artifacts["preview_video_path"])
        try:
            assert cap.isOpened()
            count, fps = 0, cap.get(cv2.CAP_PROP_FPS)
            while cap.read()[0]:
                count += 1
        finally:
            cap.release()
        assert count > 0 and count == artifacts["video_frames_written"] and fps > 0
        with wave.open(artifacts["master_audio_path"]) as audio:
            audio_ms = audio.getnframes() / audio.getframerate() * 1000
        duration = recovered.state["draft"]["total_duration_ms"]
        assert abs(count / fps * 1000 - duration) <= len(recovered.state["shots"]) * 1000 / fps
        assert abs(audio_ms - duration) <= 1
        dump(out / "recovered_media.json", {"decoded_avi_frames": count, "avi_fps": fps,
            "master_audio_ms": audio_ms, "draft_duration_ms": duration,
            "artifacts": [{"path": str(Path(path).relative_to(workspace)), "sha256": digest(path)}
                for key, path in artifacts.items() if key.endswith("_path") and path]})

        candidate = review("06_edit_v3", "--instruction", "把第1个镜头文案改为「海风掠过窗边」",
                           "--expected-version", "2", "--pause-only")
        assert candidate["version"] == 3 and candidate["status"] == "paused"
        rejected = review("07_reject_v3", "--decision", "reject", "--expected-version", "3")
        assert rejected["status"] == "rejected"
        before_rejected_resume = snapshot("07_reject_v3", tid)
        blocked = json_documents(capture("08_rejected_resume_blocked",
            [sys.executable, "-c", RESUME_WORKER, str(workspace), tid], expected=1))[-1]
        assert blocked["error"]["type"] == "ValueError" and "rejected" in blocked["error"]["message"]
        after_rejected_resume = snapshot("08_rejected_resume_blocked", tid)
        assert after_rejected_resume == before_rejected_resume
        assert after_rejected_resume.state["review_status"] == "rejected"
        assert not after_rejected_resume.state.get("render_artifacts")
        assert not (workspace / "renders" / draft_id / "v3").exists()
        assert_previous()
        meta.update(status="passed", thread_id=tid, draft_id=draft_id,
            approval_count_before_recovery=2, approval_count_after_recovery=len(recovered.state["review_history"]),
            resumed_version=2, recovered_media={"frames": count, "fps": fps, "audio_ms": audio_ms},
            same_draft_after_recovery=True, v1_hashes_unchanged=len(previous),
            rejected_resume_checkpoint_unchanged=True, rejected_version=3,
            recovery_reexecuted_nodes=[recovered.state["trace"][-1]["node"]])
    except BaseException as exc:
        meta.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        was_passed = meta["status"] == "passed"
        try:
            meta["code_sha_after_run"] = git("rev-parse", "HEAD")
            meta["source_hashes_after_run"] = source_hashes()
            meta["code_sha_unchanged"] = meta["code_sha_after_run"] == meta["code_sha"]
            meta["source_hashes_unchanged"] = meta["source_hashes_after_run"] == meta["source_hashes"]
            if not meta["code_sha_unchanged"] or not meta["source_hashes_unchanged"]:
                raise RuntimeError("Source identity changed during the experiment")
        except Exception as exc:
            meta.update(status="failed", integrity_error=f"{type(exc).__name__}: {exc}")
        meta["finished_at"] = datetime.now(TZ).isoformat()
        dump(out / "run.json", meta)
        if was_passed and meta["status"] == "failed":
            raise RuntimeError(meta["integrity_error"])
    print(json.dumps({"status": meta["status"], "report": str(out), "cases": len(meta["cases"])}))


if __name__ == "__main__":
    main()
