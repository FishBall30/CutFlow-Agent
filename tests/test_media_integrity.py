from pathlib import Path

import pytest
from PIL import Image

from cutflow_agent.media_engine import generate_storyboard_frame
from cutflow_agent.workflow import CutFlowOrchestrator


@pytest.mark.parametrize("kind", ["missing_audio", "corrupt_audio", "missing_frame", "corrupt_frame"])
def test_hitl_missing_or_corrupt_media_fails_then_recovers(tmp_path, kind):
    orch = CutFlowOrchestrator(tmp_path, render_video=False)
    try:
        paused = orch.run("12秒海边旅行，不要感叹号", interrupt_before={"render_export"})
        key = "voiceover_path" if "audio" in kind else "generated_frame_path"
        source = Path(paused.state["shots"][0][key])
        original = source.read_bytes()
        if kind.startswith("missing"):
            source.unlink()
        else:
            source.write_bytes(b"corrupt fixture")
        with pytest.raises(RuntimeError):
            orch.resume(paused.thread_id)
        checkpoint = orch.checkpointer.load_latest(paused.thread_id)
        assert checkpoint.status == "failed"
        assert "render_artifacts" not in checkpoint.state
        source.write_bytes(original)
        restored = orch.resume(paused.thread_id)
        assert restored.status == "completed"
    finally:
        orch.long_term_memory.close()
        orch.checkpointer.close()


def test_chinese_png_metadata_and_windows_font(tmp_path):
    source = tmp_path / "chinese.png"
    result = generate_storyboard_frame("s1", "海边日落与旅行记忆", "海风轻轻吹过", source)
    with Image.open(source) as image:
        assert image.info["narration"] == "海风轻轻吹过"
        assert image.info["visual_prompt"] == "海边日落与旅行记忆"
        if Path("C:/Windows/Fonts/msyh.ttc").exists():
            assert image.info["cjk_rendered"] == "true"
            assert result["cjk_rendered"] is True
