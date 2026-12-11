import hashlib
import json
import wave
from pathlib import Path

import pytest

from cutflow_agent.workflow import CutFlowOrchestrator


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_multi_turn_incremental_refinement(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行，不要感叹号", seed=10)
        old = first.state["shots"]
        old_hash = digest(old[0]["generated_frame_path"])
        result = orch.refine(first.thread_id, "把第 2 个镜头改短到 2 秒", expected_version=1)
        assert result.status == "completed"
        assert result.state["draft"]["draft_id"] == first.state["draft"]["draft_id"]
        assert result.state["draft"]["version"] == 2
        clips = result.state["draft"]["tracks"][0]["clips"]
        assert clips[1]["duration_ms"] == 2000
        assert clips[2]["start_ms"] == clips[1]["end_ms"]
        assert result.state["shots"][0] == old[0]
        assert digest(old[0]["generated_frame_path"]) == old_hash
        assert set(result.state["last_refinement"]["regenerated_audio"]) <= {old[1]["shot_id"]}
        with wave.open(result.state["shots"][1]["voiceover_path"]) as audio:
            assert audio.getnframes() / audio.getframerate() <= 2
        assert Path(first.state["render_artifacts"]["draft_json_path"]).exists()
        assert json.loads(Path(first.state["render_artifacts"]["draft_json_path"]).read_text("utf-8"))["version"] == 1
        with pytest.raises(ValueError, match="Stale"):
            orch.refine(first.thread_id, "改用16:9横屏", expected_version=1)
        third = orch.refine(first.thread_id, "改用16:9横屏")
        assert third.state["draft"]["version"] == 3
        assert third.state["draft"]["canvas"] == {"width": 1280, "height": 720}
        assert third.state["last_refinement"]["regenerated_audio"] == []
        assert len(third.state["last_refinement"]["regenerated_frames"]) == len(old)
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_hitl_edit_survives_fresh_orchestrator(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    first = orch.run("12秒旅行，不要感叹号", interrupt_before={"render_export"})
    assert first.status == "paused"
    assert "render_artifacts" not in first.state
    orch.long_term_memory.close()
    orch.checkpointer.close()
    resumed = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        edited = resumed.refine(first.thread_id, '把第1个镜头文案改为「海风，轻轻吹过」', interrupt_before={"render_export"})
        assert edited.status == "paused"
        assert "render_artifacts" not in edited.state
        result = resumed.resume(first.thread_id)
        assert result.status == "completed"
        assert "海风，轻轻吹过" in Path(result.state["render_artifacts"]["srt_path"]).read_text("utf-8")
        assert result.state["last_refinement"]["regenerated_audio"] == [first.state["shots"][0]["shot_id"]]
        assert len([t for t in result.trace if t["node"] == "script_planner"]) == len([t for t in first.trace if t["node"] == "script_planner"])
    finally:
        resumed.long_term_memory.close()
        resumed.checkpointer.close()


@pytest.mark.parametrize("instruction", ["把第999个镜头改成2秒", "把第2个镜头改成0秒", "改用16:9横屏，删除所有素材", "", "把第1个镜头文案改为「违禁！语句」"])
def test_invalid_edit_does_not_mutate_checkpoint(tmp_path, instruction):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒旅行，不要感叹号", seed=3)
        before = orch.checkpointer.load_latest(first.thread_id)
        with pytest.raises(ValueError):
            orch.refine(first.thread_id, instruction)
        after = orch.checkpointer.load_latest(first.thread_id)
        assert after.state == before.state
        assert after.created_at == before.created_at
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_missing_thread_and_combined_edit(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        with pytest.raises(KeyError):
            orch.refine("missing", "去掉所有感叹号")
        first = orch.run("12秒海边旅行", seed=3)
        result = orch.refine(first.thread_id, "把第2个镜头改短到2秒，语气更活泼，去掉所有感叹号")
        assert result.state["draft"]["tracks"][0]["clips"][1]["duration_ms"] == 2000
        assert all("！" not in s["narration"] and "!" not in s["narration"] for s in result.state["shots"])
        assert result.state["brief"]["tone"] == "energetic"
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_checkpoint_revision_rejects_stale_writer(tmp_path):
    import copy
    import time
    from cutflow_agent.state_graph import CheckpointRecord, SQLiteCheckpointer
    first = SQLiteCheckpointer(tmp_path / "compare.db")
    second = SQLiteCheckpointer(tmp_path / "compare.db")
    try:
        original = CheckpointRecord("t", 1, "render_export", "paused", {"draft": {"version": 1}}, time.time())
        first.save(original)
        stale = second.load_latest("t")
        revised = CheckpointRecord("t", 2, "render_export", "paused", {"draft": {"version": 2}}, time.time())
        first.save_revision(revised, original)
        with pytest.raises(ValueError, match="changed"):
            second.save_revision(copy.deepcopy(revised), stale)
        assert first.load_latest("t").state["draft"]["version"] == 2
    finally:
        first.close()
        second.close()
