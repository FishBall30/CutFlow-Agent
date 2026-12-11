import importlib.util
import json
from pathlib import Path

import pytest

from cutflow_agent.cli import main
from cutflow_agent.workflow import CutFlowOrchestrator


def demo_module():
    path = Path(__file__).resolve().parents[1] / "scripts/demo_hitl_cli.py"
    spec = importlib.util.spec_from_file_location("review_demo", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def close(agent):
    agent.long_term_memory.close()
    agent.checkpointer.close()


def test_quality_failure_is_retained_but_not_exported(tmp_path):
    agent = CutFlowOrchestrator(tmp_path, max_replans=0, render_video=False)
    try:
        result = agent.run("12秒海边旅行")
        assert result.status == "quality_rejected"
        assert result.state["critic_feedback"]["issues"]
        assert result.state["shots"] and result.state["draft"]
        assert not result.state["render_artifacts"]
        assert not (tmp_path / "renders").exists()
        assert agent.resume(result.thread_id).status == "quality_rejected"
        assert all(t["tool"] != "compose_timeline_video" for t in result.state["tool_calls"])
    finally:
        close(agent)


def test_cli_quality_failure_has_nonzero_exit_and_structured_stderr(tmp_path, monkeypatch, capsys):
    def no_replans(*args, **kwargs):
        return CutFlowOrchestrator(*args, max_replans=0, **kwargs)
    monkeypatch.setattr("cutflow_agent.cli.CutFlowOrchestrator", no_replans)
    code = main(["run", "--workspace", str(tmp_path), "--prompt", "12秒海边旅行", "--no-video"])
    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    result = json.loads(captured.err)
    assert result["status"] == "quality_rejected"
    assert not result["critic_feedback"]["passed"]
    assert not result["render_artifacts"]


def test_rejection_is_durable_and_cannot_be_bypassed_by_resume(tmp_path):
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    paused = agent.run("12秒海边旅行", interrupt_before={"render_export"})
    rejected = agent.review(paused.thread_id, "reject", expected_version=1)
    assert rejected.status == "rejected"
    assert not (tmp_path / "renders").exists()
    close(agent)
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        with pytest.raises(ValueError, match="rejected"):
            agent.resume(paused.thread_id)
        edited = agent.refine(paused.thread_id, "把第1个镜头文案改为「海风轻轻吹过」",
                              expected_version=1, interrupt_before={"render_export"})
        assert edited.status == "paused" and edited.state["review_status"] == "pending"
        with pytest.raises(ValueError, match="pending approval"):
            agent.resume(paused.thread_id)
        with pytest.raises(ValueError, match="Stale"):
            agent.review(paused.thread_id, "approve", expected_version=1)
        approved = agent.review(paused.thread_id, "approve", expected_version=2)
        assert approved.status == "completed"
        assert [d["decision"] for d in approved.state["review_history"]] == ["reject", "approve"]
    finally:
        close(agent)


def test_approval_cannot_override_failed_quality_critic(tmp_path):
    agent = CutFlowOrchestrator(tmp_path, max_replans=0, render_video=False)
    try:
        paused = agent.run("12秒海边旅行", interrupt_before={"render_export"})
        assert not paused.state["critic_passed"]
        with pytest.raises(ValueError, match="quality critic"):
            agent.review(paused.thread_id, "approve", expected_version=1)
        assert not (tmp_path / "renders").exists()
    finally:
        close(agent)


def test_interactive_edit_then_reject_preserves_pending_work(tmp_path, monkeypatch, capsys):
    answers = iter(["edit", "把第1个镜头文案改为「海风轻轻吹过」", "reject"])
    monkeypatch.setattr("builtins.input", lambda: next(answers))
    assert demo_module().main(["--workspace", str(tmp_path), "--no-video"]) == 0
    output = capsys.readouterr().out
    assert '"status": "rejected"' in output
    assert "海风轻轻吹过" in output
    assert not (tmp_path / "renders").exists()


def test_missing_interactive_input_does_not_auto_approve(tmp_path, monkeypatch, capsys):
    def eof():
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert demo_module().main(["--workspace", str(tmp_path), "--no-video"]) == 2
    assert "unapproved" in capsys.readouterr().err
    assert not (tmp_path / "renders").exists()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("edit", [False, True])
def test_demo_persists_initial_and_legacy_review_and_never_auto_approves(tmp_path, monkeypatch, capsys, legacy, edit):
    args = ["--workspace", str(tmp_path), "--no-video"]
    if legacy:
        agent = CutFlowOrchestrator(tmp_path, render_video=False)
        try:
            saved = agent.run("12秒海边旅行", interrupt_before={"render_export"})
            assert "review_status" not in saved.state
            args += ["--thread-id", saved.thread_id]
        finally:
            close(agent)
    if edit:
        args += ["--instruction", "把第1个镜头文案改为「海风轻轻吹过」"]
        def eof():
            raise EOFError
        monkeypatch.setattr("builtins.input", eof)
    else:
        args += ["--pause-only"]
    assert demo_module().main(args) == (2 if edit else 0)
    tid = json.loads(capsys.readouterr().out.splitlines()[0])["thread_id"]
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        record = agent.checkpointer.load_latest(tid)
        assert record.status == "paused" and record.state["review_status"] == "pending"
        assert record.state["draft"]["version"] == (2 if edit else 1)
        assert record.state.get("review_history", []) == []
        with pytest.raises(ValueError, match="pending approval"):
            agent.resume(tid)
        assert not (tmp_path / "renders").exists()
    finally:
        close(agent)


def test_reviewed_refine_returns_pending_and_patch_cannot_forge_approval(tmp_path, capsys):
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        paused = agent.run("12秒海边旅行", require_review=True)
        with pytest.raises(ValueError, match="pending approval"):
            agent.resume(paused.thread_id)
        approved = agent.review(paused.thread_id, "approve", expected_version=1)
        assert approved.status == "completed"
        old_export = Path(approved.state["render_artifacts"]["draft_json_path"]).read_bytes()
        edited = agent.refine(paused.thread_id, "把第1个镜头文案改为「海风轻轻吹过」", expected_version=1)
        assert edited.status == "paused" and edited.state["review_status"] == "pending"
        assert edited.state["draft"]["version"] == 2
        assert edited.state["last_refinement"]["export_recomposed"] is False
        assert edited.state["refinement_history"][-1]["export_recomposed"] is False
        record = agent.checkpointer.load_latest(paused.thread_id)
        with pytest.raises(ValueError, match="state_patch"):
            agent.resume(paused.thread_id, state_patch={"review_status": "approved"}, interrupt_before={"render_export"})
        assert agent.checkpointer.load_latest(paused.thread_id) == record
        edited.state["review_status"] = "approved"
        with pytest.raises(ValueError, match="current version"):
            agent._node_render_export(edited.state)
        assert Path(approved.state["render_artifacts"]["draft_json_path"]).read_bytes() == old_export
    finally:
        close(agent)
    assert main(["refine", "--workspace", str(tmp_path), "--thread-id", paused.thread_id,
                 "--instruction", "把第1个镜头文案改为「海风掠过窗边」", "--expected-version", "2", "--no-video"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    assert result["status"] == "paused" and result["review_status"] == "pending"
    assert result["draft_version"] == 3 and result["render_artifacts"] is None
    assert result["last_refinement"]["export_recomposed"] is False
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        final = agent.review(paused.thread_id, "approve", expected_version=3)
        assert final.status == "completed"
        assert final.state["last_refinement"]["export_recomposed"] is True
        assert [entry["export_recomposed"] for entry in final.state["refinement_history"]] == [False, True]
    finally:
        close(agent)


@pytest.mark.parametrize("failure", ["invalid_instruction", "media_error"])
def test_legacy_completed_failed_review_edit_keeps_original_checkpoint(tmp_path, monkeypatch, capsys, failure):
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        completed = agent.run("12秒海边旅行")
        original = agent.checkpointer.load_latest(completed.thread_id)
        old_export = Path(completed.state["render_artifacts"]["draft_json_path"]).read_bytes()
        with pytest.raises(ValueError, match="pause before"):
            agent.begin_review(completed.thread_id, expected_version=1)
        assert agent.checkpointer.load_latest(completed.thread_id) == original
    finally:
        close(agent)
    module = demo_module()
    if failure == "media_error":
        def fail_media(*args, **kwargs):
            opened = CutFlowOrchestrator(*args, **kwargs)
            opened.mcp_server.inject_transient_faults("generate_storyboard_frame", fail_count=3)
            return opened
        monkeypatch.setattr(module, "CutFlowOrchestrator", fail_media)
    args = ["--workspace", str(tmp_path), "--thread-id", completed.thread_id,
            "--expected-version", "1", "--pause-only", "--no-video", "--instruction"]
    instruction = "不支持的修改指令" if failure == "invalid_instruction" else "把第1个镜头文案改为「海风轻轻吹过」"
    assert module.main([*args, instruction]) == 1
    assert json.loads(capsys.readouterr().err)["status"] == "failed"
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        assert agent.checkpointer.load_latest(completed.thread_id) == original
        assert Path(completed.state["render_artifacts"]["draft_json_path"]).read_bytes() == old_export
    finally:
        close(agent)
    assert demo_module().main([*args, "把第1个镜头文案改为「海风轻轻吹过」"]) == 0
    capsys.readouterr()
    agent = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        current = agent.checkpointer.load_latest(completed.thread_id)
        assert current.status == "paused" and current.state["review_status"] == "pending"
        assert current.state["draft"]["version"] == 2
        with pytest.raises(ValueError, match="pending approval"):
            agent.resume(completed.thread_id)
    finally:
        close(agent)
