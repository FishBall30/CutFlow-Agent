"""Timeline DSL compiler, validator, auto-repair engine, and SRT exporter.

Models core video-editing invariants used by cloud editing / creative agents:
- Track-level non-overlapping interval enforcement (interval sweep algorithm)
- Duration budget alignment against target creative brief
- Video/audio/subtitle synchronization check
- Automatic ripple-snap repair for minor overlaps or dead-air gaps
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Iterable

from .models import AspectRatio, Clip, StoryboardShot, TimelineDraft, Track

CANVAS_BY_RATIO: dict[AspectRatio, tuple[int, int]] = {
    "9:16": (720, 1280),
    "16:9": (1280, 720),
    "1:1": (1080, 1080),
}


@dataclass
class ValidationResult:
    """Validation outcome for a TimelineDraft."""

    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class TimelineCompiler:
    """Compiles storyboard shots into a validated multi-track TimelineDraft."""

    @staticmethod
    def compile_from_shots(
        shots: Iterable[StoryboardShot],
        aspect_ratio: AspectRatio = "9:16",
        fps: int = 24,
        include_voiceover: bool = True,
        include_subtitles: bool = True,
        draft_id: str | None = None,
        metadata: dict | None = None,
    ) -> TimelineDraft:
        width, height = CANVAS_BY_RATIO.get(aspect_ratio, (720, 1280))
        ordered_shots = sorted(shots, key=lambda s: s.order)

        video_clips: list[Clip] = []
        audio_clips: list[Clip] = []
        subtitle_clips: list[Clip] = []

        cursor_ms = 0
        for idx, shot in enumerate(ordered_shots, start=1):
            # Sync clip length with generated voiceover when voiceover exists and is longer
            effective_duration = max(500, int(shot.duration_ms))
            if include_voiceover and shot.voiceover_duration_ms:
                effective_duration = max(effective_duration, int(shot.voiceover_duration_ms))

            start_ms = cursor_ms
            end_ms = start_ms + effective_duration
            cursor_ms = end_ms

            source_uri = shot.generated_frame_path or shot.asset_id or f"generated://{shot.shot_id}"
            video_clips.append(
                Clip(
                    clip_id=f"vclip_{idx:02d}",
                    track_type="video",
                    start_ms=start_ms,
                    end_ms=end_ms,
                    source_uri=source_uri,
                    transition=shot.transition,
                    metadata={
                        "shot_id": shot.shot_id,
                        "mood": shot.mood,
                        "visual_prompt": shot.visual_prompt,
                    },
                )
            )

            if include_voiceover and shot.narration.strip():
                vo_end = start_ms + min(
                    effective_duration,
                    int(shot.voiceover_duration_ms or effective_duration),
                )
                audio_clips.append(
                    Clip(
                        clip_id=f"aclip_{idx:02d}",
                        track_type="audio",
                        start_ms=start_ms,
                        end_ms=vo_end,
                        source_uri=shot.voiceover_path or f"tts://{shot.shot_id}.wav",
                        text=shot.narration,
                        metadata={"shot_id": shot.shot_id},
                    )
                )

            if include_subtitles and shot.narration.strip():
                subtitle_clips.append(
                    Clip(
                        clip_id=f"sclip_{idx:02d}",
                        track_type="subtitle",
                        start_ms=start_ms,
                        end_ms=end_ms,
                        text=shot.narration.strip(),
                        metadata={"shot_id": shot.shot_id},
                    )
                )

        tracks = [Track(track_id="track_video_main", track_type="video", clips=video_clips)]
        if include_voiceover:
            tracks.append(Track(track_id="track_audio_vo", track_type="audio", clips=audio_clips))
        if include_subtitles:
            tracks.append(Track(track_id="track_sub_main", track_type="subtitle", clips=subtitle_clips))

        return TimelineDraft(
            draft_id=draft_id or f"draft_{uuid.uuid4().hex[:10]}",
            aspect_ratio=aspect_ratio,
            fps=fps,
            canvas_width=width,
            canvas_height=height,
            tracks=tracks,
            metadata=metadata or {},
        )

    @staticmethod
    def validate(
        draft: TimelineDraft,
        target_duration_ms: int | None = None,
        tolerance_ratio: float = 0.25,
    ) -> ValidationResult:
        errors: list[str] = []
        warnings: list[str] = []

        if draft.fps <= 0 or draft.canvas_width <= 0 or draft.canvas_height <= 0:
            errors.append("Invalid canvas dimensions or FPS.")

        video_track = draft.get_track("video")
        if video_track is None or not video_track.clips:
            errors.append("Timeline must contain a non-empty main video track.")

        for track in draft.tracks:
            sorted_clips = sorted(track.clips, key=lambda c: (c.start_ms, c.end_ms))
            prev_end = 0
            for idx, clip in enumerate(sorted_clips):
                if clip.start_ms < 0 or clip.end_ms <= clip.start_ms:
                    errors.append(
                        f"Track '{track.track_id}' clip '{clip.clip_id}' has invalid range "
                        f"[{clip.start_ms}, {clip.end_ms}]."
                    )
                if idx > 0 and clip.start_ms < prev_end:
                    errors.append(
                        f"Track '{track.track_id}' overlap detected at clip '{clip.clip_id}': "
                        f"start_ms={clip.start_ms} < prev_end={prev_end}."
                    )
                if track.track_type == "video" and idx > 0 and clip.start_ms > prev_end:
                    warnings.append(
                        f"Video track has dead-air gap [{prev_end}, {clip.start_ms}] ms."
                    )
                prev_end = max(prev_end, clip.end_ms)

        # Cross-track sync check: audio & subtitles should not exceed video end by > 250ms
        if video_track and video_track.clips:
            video_end = max(c.end_ms for c in video_track.clips)
            for track_type in ("audio", "subtitle"):
                track = draft.get_track(track_type)
                if track and track.clips:
                    t_end = max(c.end_ms for c in track.clips)
                    if t_end > video_end + 250:
                        errors.append(
                            f"Track '{track_type}' overflows main video track "
                            f"({t_end}ms > {video_end}ms)."
                        )

        if target_duration_ms and draft.total_duration_ms > 0:
            delta = abs(draft.total_duration_ms - target_duration_ms)
            if delta > target_duration_ms * tolerance_ratio:
                warnings.append(
                    f"Total duration {draft.total_duration_ms}ms deviates from target "
                    f"{target_duration_ms}ms by {delta}ms."
                )

        return ValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)

    @staticmethod
    def repair_overlaps_and_gaps(draft: TimelineDraft) -> TimelineDraft:
        """Deterministically repairs track overlaps via ripple shifting and removes video gaps."""
        for track in draft.tracks:
            track.clips.sort(key=lambda c: (c.start_ms, c.end_ms))
            cursor = 0
            for clip in track.clips:
                duration = max(300, clip.end_ms - clip.start_ms)
                if track.track_type == "video":
                    # Main video track stays gapless (magnetic timeline like CapCut)
                    clip.start_ms = cursor
                    clip.end_ms = cursor + duration
                else:
                    if clip.start_ms < cursor:
                        clip.start_ms = cursor
                        clip.end_ms = cursor + duration
                cursor = clip.end_ms

        # Clamp non-video tracks to main video duration so A/V never overflows
        video_track = draft.get_track("video")
        if video_track and video_track.clips:
            video_end = max(c.end_ms for c in video_track.clips)
            for track in draft.tracks:
                if track.track_type != "video":
                    clamped: list[Clip] = []
                    for clip in track.clips:
                        if clip.start_ms >= video_end:
                            continue
                        clip.end_ms = min(clip.end_ms, video_end)
                        if clip.end_ms > clip.start_ms:
                            clamped.append(clip)
                    track.clips = clamped

        draft.version += 1
        return draft

    @staticmethod
    def export_srt(draft: TimelineDraft) -> str:
        """Exports the subtitle track to standard SRT format."""
        sub_track = draft.get_track("subtitle")
        if not sub_track or not sub_track.clips:
            return ""

        def fmt_ts(ms: int) -> str:
            hours, rem = divmod(ms, 3_600_000)
            minutes, rem = divmod(rem, 60_000)
            seconds, millis = divmod(rem, 1_000)
            return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"

        blocks: list[str] = []
        for idx, clip in enumerate(sorted(sub_track.clips, key=lambda c: c.start_ms), start=1):
            blocks.append(f"{idx}\n{fmt_ts(clip.start_ms)} --> {fmt_ts(clip.end_ms)}\n{clip.text.strip()}\n")
        return "\n".join(blocks).strip() + "\n"
