"""Core domain models for CutFlow-Agent.

These schemas model a simplified Jianying / CapCut-style creative pipeline:
CreativeBrief -> StoryboardShot[] -> AssetItem[] -> TimelineDraft (Tracks & Clips)
with structured CriticFeedback and execution TraceEvents for observability.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

AspectRatio = Literal["9:16", "16:9", "1:1"]
TrackType = Literal["video", "audio", "subtitle", "effect"]
MediaType = Literal["image", "video", "audio"]


@dataclass
class CreativeBrief:
    """Structured creative specification parsed from a user's fuzzy prompt."""

    user_id: str
    raw_prompt: str
    theme: str
    target_duration_ms: int = 12000
    aspect_ratio: AspectRatio = "9:16"
    pacing: Literal["fast", "balanced", "slow"] = "balanced"
    tone: str = "warm"
    language: str = "zh-CN"
    require_voiceover: bool = True
    require_subtitles: bool = True
    forbidden_patterns: list[str] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StoryboardShot:
    """Single planned shot in a long-horizon creative storyboard."""

    shot_id: str
    order: int
    visual_prompt: str
    narration: str
    duration_ms: int
    mood: str = "warm"
    transition: str = "crossfade"
    preferred_tags: list[str] = field(default_factory=list)
    asset_id: str | None = None
    generated_frame_path: str | None = None
    voiceover_path: str | None = None
    voiceover_duration_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AssetItem:
    """Cloud album multimodal asset metadata."""

    asset_id: str
    title: str
    description: str
    media_type: MediaType
    tags: list[str]
    duration_ms: int
    aspect_ratio: AspectRatio
    color_palette: list[str] = field(default_factory=list)
    uri: str = ""
    quality_score: float = 0.85

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Clip:
    """Single timeline clip placed on a specific track."""

    clip_id: str
    track_type: TrackType
    start_ms: int
    end_ms: int
    source_uri: str = ""
    text: str = ""
    transition: str = "none"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration_ms"] = self.duration_ms
        return data


@dataclass
class Track:
    """Track holding ordered non-overlapping clips."""

    track_id: str
    track_type: TrackType
    clips: list[Clip] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id,
            "track_type": self.track_type,
            "clips": [clip.to_dict() for clip in self.clips],
        }


@dataclass
class TimelineDraft:
    """Jianying / CapCut-inspired draft_content JSON schema."""

    draft_id: str
    aspect_ratio: AspectRatio
    fps: int = 24
    canvas_width: int = 720
    canvas_height: int = 1280
    tracks: list[Track] = field(default_factory=list)
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def total_duration_ms(self) -> int:
        end_times = [
            clip.end_ms
            for track in self.tracks
            for clip in track.clips
        ]
        return max(end_times, default=0)

    def get_track(self, track_type: TrackType) -> Track | None:
        for track in self.tracks:
            if track.track_type == track_type:
                return track
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "version": self.version,
            "aspect_ratio": self.aspect_ratio,
            "fps": self.fps,
            "canvas": {"width": self.canvas_width, "height": self.canvas_height},
            "total_duration_ms": self.total_duration_ms,
            "tracks": [track.to_dict() for track in self.tracks],
            "metadata": self.metadata,
        }


@dataclass
class CriticFeedback:
    """Structured quality critique driving replanning decisions."""

    passed: bool
    overall_score: float
    issues: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    subscores: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TraceEvent:
    """Structured trace span recorded by the StateGraph and MCP runtime."""

    step: int
    node: str
    event_type: str
    duration_ms: float
    status: str = "ok"
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
