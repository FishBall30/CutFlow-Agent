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
        assert result.state["last_refinement"]["export_recomposed"] is True
        assert result.state["refinement_history"][-1]["export_recomposed"] is True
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


@pytest.mark.parametrize("instruction", ["把第999个镜头改成2秒", "把第2个镜头改成0秒", "改用16:9横屏，删除所有素材", "", "把第1个镜头文案改为「违禁！语句」",
    "把第1个镜头文案改为「A」，把第2个镜头文案改为「B」", "把第1个镜头文案改为「A」，语气更活泼"])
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


@pytest.mark.parametrize("instruction", [
    '把第1个镜头文案改为「海风，轻轻吹过」',
    '把第1个镜头文案改为“海风，轻轻吹过”',
    '把第1个镜头文案改为"海风，轻轻吹过"',
])
def test_caption_accepts_one_matching_quote_pair_with_comma(instruction):
    from cutflow_agent.refinement import parse_edits
    assert parse_edits(instruction) == [("caption", (0, "海风，轻轻吹过"))]


@pytest.mark.parametrize("instruction", [
    '把第1个镜头文案改为「A”',
    '把第1个镜头文案改为“A」',
    '把第1个镜头文案改为"A"，把第2个镜头文案改为"B"',
])
def test_caption_rejects_mismatched_quotes_and_multiple_commands(instruction):
    from cutflow_agent.refinement import parse_edits
    with pytest.raises(ValueError, match="Unsupported"):
        parse_edits(instruction)


def test_missing_thread_and_combined_edit(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        with pytest.raises(KeyError):
            orch.refine("missing", "去掉所有感叹号")
        first = orch.run("12秒海边旅行", seed=3)
        result = orch.refine(first.thread_id, "把第2个镜头改短到2秒，语气更活泼，去掉所有感叹号")
        assert result.state["draft"]["tracks"][0]["clips"][1]["duration_ms"] == 2000
        assert all("！" not in s["narration"] and "!" not in s["narration"] for s in result.state["shots"])
        assert result.state["brief"]["tone"] == first.state["brief"]["tone"]
        assert result.state["shots"][1]["mood"] == "energetic"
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


def test_documented_combined_edit_is_local_and_reuses_other_shots(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行", seed=3)
        before = first.state["shots"]
        hashes = {s[key]: digest(s[key]) for s in before for key in ("generated_frame_path", "voiceover_path")}
        result = orch.refine(first.thread_id, "把第 2 个镜头改短到 2 秒，语气更活泼", expected_version=1)
        assert result.state["draft"]["version"] == 2
        assert result.state["draft"]["tracks"][0]["clips"][1]["duration_ms"] == 2000
        assert result.state["shots"][1]["mood"] == "energetic"
        for index in (0, 2, 3):
            assert result.state["shots"][index] == before[index]
        assert all(digest(path) == value for path, value in hashes.items())
        refinement = result.state["last_refinement"]
        assert refinement["regenerated_frames"] == [before[1]["shot_id"]]
        assert refinement["regenerated_audio"] == [before[1]["shot_id"]]
        assert refinement["tone_scopes"] == [{"scope": "shot", "shot_id": before[1]["shot_id"], "tone": "energetic"}]
        assert result.state["brief"]["tone"] == first.state["brief"]["tone"]
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


@pytest.mark.parametrize("instruction", ["语气更活泼", "把第2个镜头改短到2秒，全片语气更活泼"])
def test_global_tone_is_still_explicitly_available(tmp_path, instruction):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行", seed=3)
        result = orch.refine(first.thread_id, instruction)
        assert all(shot["mood"] == "energetic" for shot in result.state["shots"])
        assert result.state["brief"]["tone"] == "energetic"
        assert result.state["last_refinement"]["tone_scopes"] == [{"scope": "all_shots", "tone": "energetic"}]
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_failed_generation_preserves_old_version_and_can_retry(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行", seed=3)
        before = orch.checkpointer.load_latest(first.thread_id)
        orch.mcp_server.inject_transient_faults("generate_storyboard_frame", fail_count=3)
        with pytest.raises(RuntimeError, match="failed after 3"):
            orch.refine(first.thread_id, "第2个镜头语气更活泼", expected_version=1)
        assert orch.checkpointer.load_latest(first.thread_id) == before
        result = orch.refine(first.thread_id, "第2个镜头语气更活泼", expected_version=1)
        assert result.state["draft"]["version"] == 2
        assert len(result.state["refinement_history"]) == 1
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_failed_export_resumes_same_revision_without_regenerating_media(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行", seed=3)
        old_output = Path(first.state["render_artifacts"]["draft_json_path"])
        old_hash = digest(old_output)
        orch.mcp_server.inject_transient_faults("compose_timeline_video", fail_count=3)
        with pytest.raises(RuntimeError, match="failed after 3"):
            orch.refine(first.thread_id, "第2个镜头语气更活泼", expected_version=1)
        pending = orch.checkpointer.load_latest(first.thread_id)
        assert pending.status == "failed"
        assert pending.next_node == "render_export"
        assert pending.state["draft"]["version"] == 2
        assert "render_artifacts" not in pending.state
        assets = {s[key]: digest(s[key]) for s in pending.state["shots"] for key in ("generated_frame_path", "voiceover_path")}
        result = orch.resume(first.thread_id)
        assert result.status == "completed"
        assert result.state["draft"]["version"] == 2
        assert len(result.state["refinement_history"]) == 1
        assert all(digest(path) == value for path, value in assets.items())
        assert digest(old_output) == old_hash
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_stale_version_is_rejected_before_media_work(tmp_path):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        first = orch.run("12秒海边旅行", seed=3)
        orch.refine(first.thread_id, "第2个镜头语气更活泼", expected_version=1)
        before = orch.checkpointer.load_latest(first.thread_id)
        metrics_count = len(orch.mcp_server.metrics)
        files = set(tmp_path.rglob("*.png")) | set(tmp_path.rglob("*.wav"))
        with pytest.raises(ValueError, match="Stale"):
            orch.refine(first.thread_id, "改用16:9横屏", expected_version=1)
        assert len(orch.mcp_server.metrics) == metrics_count
        assert files == set(tmp_path.rglob("*.png")) | set(tmp_path.rglob("*.wav"))
        assert orch.checkpointer.load_latest(first.thread_id) == before
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()
