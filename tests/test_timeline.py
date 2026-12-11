from cutflow_agent.models import Clip, StoryboardShot, TimelineDraft, Track
from cutflow_agent.timeline import TimelineCompiler


def test_compile_and_validate_clean_timeline():
    shots = [
        StoryboardShot("s1", 1, "sunset beach", "海边日落开启旅行。", 3000, voiceover_duration_ms=2600),
        StoryboardShot("s2", 2, "coffee shop", "手冲咖啡带来清晨暖意。", 3000, voiceover_duration_ms=3400),
    ]
    draft = TimelineCompiler.compile_from_shots(shots, aspect_ratio="9:16")
    val = TimelineCompiler.validate(draft, target_duration_ms=6400)
    assert val.valid is True
    assert val.errors == []
    # Shot 2 synced to longer voiceover duration (3400ms)
    assert draft.total_duration_ms == 6400
    srt = TimelineCompiler.export_srt(draft)
    assert "00:00:00,000 --> 00:00:03,000" in srt
    assert "手冲咖啡带来清晨暖意。" in srt


def test_overlap_detection_and_ripple_repair():
    bad_draft = TimelineDraft(
        draft_id="draft_bad",
        aspect_ratio="9:16",
        tracks=[
            Track(
                track_id="track_video_main",
                track_type="video",
                clips=[
                    Clip("v1", "video", 0, 3000),
                    Clip("v2", "video", 2500, 5000),  # overlaps v1 by 500ms
                ],
            ),
            Track(
                track_id="track_audio_vo",
                track_type="audio",
                clips=[
                    Clip("a1", "audio", 0, 8000),  # overflows video track
                ],
            ),
        ],
    )
    before = TimelineCompiler.validate(bad_draft)
    assert before.valid is False
    assert any("overlap" in err.lower() for err in before.errors)
    assert any("overflows" in err.lower() for err in before.errors)

    repaired = TimelineCompiler.repair_overlaps_and_gaps(bad_draft)
    after = TimelineCompiler.validate(repaired)
    assert after.valid is True
    assert repaired.version == 2
    assert repaired.total_duration_ms == 5500
