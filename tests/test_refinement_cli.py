import json
import os
from pathlib import Path
import subprocess
import sys

from cutflow_agent.cli import main
from cutflow_agent.workflow import CutFlowOrchestrator


def invoke_cli(args, cwd):
    result = subprocess.run([sys.executable, "-m", "cutflow_agent.cli", *args], cwd=cwd,
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8",
             "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}, timeout=30)
    return result, json.loads(result.stdout if result.returncode == 0 else result.stderr)


def test_run_refine_and_stale_version_in_separate_cli_processes(tmp_path):
    creator_cwd, editor_cwd = tmp_path / "creator", tmp_path / "editor"
    creator_cwd.mkdir()
    editor_cwd.mkdir()
    workspace = creator_cwd / "drafts"
    proc, first = invoke_cli(["run", "--workspace", "drafts", "--prompt", "12秒海边旅行", "--no-video"], creator_cwd)
    assert proc.returncode == 0
    assert first["draft_version"] == 1
    assert Path(first["render_artifacts"]["draft_json_path"]).is_absolute()
    command = ["refine", "--workspace", str(workspace), "--thread-id", first["thread_id"],
               "--instruction", "把第2个镜头改短到2秒，语气更活泼", "--expected-version", "1", "--no-video"]
    proc, second = invoke_cli(command, editor_cwd)
    assert proc.returncode == 0
    assert second["status"] == "completed"
    assert second["draft_id"] == first["draft_id"]
    assert second["draft_version"] == 2
    assert second["last_refinement"]["reused_frames"] == 3
    assert Path(second["render_artifacts"]["draft_json_path"]).is_absolute()
    proc, error = invoke_cli(command, editor_cwd)
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert error["status"] == "failed"
    assert error["checkpoint_status"] == "completed"
    assert error["draft_version"] == 2
    assert error["error"]["type"] == "ValueError"
    assert "Stale" in error["error"]["message"]


def test_paused_relative_workspace_resumes_from_another_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    orch = CutFlowOrchestrator("relative", render_video=False)
    paused = orch.run("12秒海边旅行", interrupt_before={"render_export"})
    orch.long_term_memory.close()
    orch.checkpointer.close()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    reopened = CutFlowOrchestrator(tmp_path / "relative", render_video=False)
    try:
        result = reopened.resume(paused.thread_id)
        assert result.status == "completed"
        assert Path(result.state["render_artifacts"]["draft_json_path"]).is_absolute()
    finally:
        reopened.long_term_memory.close()
        reopened.checkpointer.close()


def test_cli_refine_closes_databases_when_edit_is_rejected(monkeypatch, tmp_path, capsys):
    original = CutFlowOrchestrator
    opened = []
    def capture(*args, **kwargs):
        orch = original(*args, **kwargs)
        opened.append(orch)
        return orch
    monkeypatch.setattr("cutflow_agent.cli.CutFlowOrchestrator", capture)
    code = main(["refine", "--workspace", str(tmp_path), "--thread-id", "unknown", "--instruction", "语气更活泼"])
    assert code == 1
    assert json.loads(capsys.readouterr().err)["error"]["type"] == "KeyError"
    import sqlite3
    import pytest
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].checkpointer.load_latest("unknown")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].long_term_memory.get_preferences("unknown")


def test_cli_run_failure_returns_saved_checkpoint_thread_id(monkeypatch, tmp_path, capsys):
    original = CutFlowOrchestrator
    def fail_render(*args, **kwargs):
        orch = original(*args, **kwargs)
        orch.mcp_server.inject_transient_faults("compose_timeline_video", fail_count=3)
        return orch
    monkeypatch.setattr("cutflow_agent.cli.CutFlowOrchestrator", fail_render)
    code = main(["run", "--workspace", str(tmp_path), "--prompt", "12秒海边旅行", "--no-video"])
    output = capsys.readouterr()
    assert code == 1
    assert output.out == ""
    error = json.loads(output.err)
    assert error["thread_id"].startswith("thread_")
    assert error["checkpoint_status"] == "failed"
    assert error["draft_version"] == 1
    from cutflow_agent.state_graph import SQLiteCheckpointer
    store = SQLiteCheckpointer(tmp_path / "checkpoints.db")
    try:
        record = store.load_latest(error["thread_id"])
        assert record is not None
        assert record.status == "failed"
        assert record.next_node == "render_export"
    finally:
        store.close()
