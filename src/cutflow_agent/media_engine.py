"""Local multimodal media synthesis engine (Image + WAV Voiceover + Video Render).

Produces real, inspectable multimodal artifacts without external paid APIs so
every timeline compilation can be visually and acoustically verified in CI:
- Storyboard frame synthesis via Pillow (fallback to PPM if Pillow absent)
- Syllable-paced WAV voiceover synthesis via Python stdlib `wave`
- Multi-clip timeline video composition with crossfade transitions via OpenCV
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
import wave
from pathlib import Path
from typing import Any

from .models import AspectRatio, TimelineDraft
from .timeline import CANVAS_BY_RATIO, TimelineCompiler

try:
    from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]

MOOD_PALETTES: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "warm": ((245, 158, 11), (124, 45, 18)),
    "energetic": ((236, 72, 153), (49, 46, 129)),
    "tech": ((14, 165, 233), (15, 23, 42)),
    "calm": ((16, 185, 129), (15, 118, 110)),
    "cinematic": ((71, 85, 105), (15, 23, 42)),
}


def estimate_speech_duration_ms(text: str, pacing: str = "balanced") -> int:
    """Estimates natural voiceover duration from CJK chars & Latin words."""
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin_words = len([w for w in text.split() if any(c.isascii() and c.isalnum() for c in w)])
    units = max(4, cjk_count + latin_words * 2)
    ms_per_unit = {"fast": 185, "balanced": 230, "slow": 285}.get(pacing, 230)
    return max(1200, min(9000, int(units * ms_per_unit)))


def synthesize_voiceover_wav(
    text: str,
    output_path: str | Path,
    *,
    pacing: str = "balanced",
    sample_rate: int = 16000,
) -> dict[str, Any]:
    """Generates a valid 16kHz mono PCM WAV track paced to the narration text."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    duration_ms = estimate_speech_duration_ms(text, pacing=pacing)
    total_frames = int(sample_rate * (duration_ms / 1000.0))

    # Deterministic base pitch derived from text hash for acoustic variety per shot
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    base_freq = 210.0 + (digest[0] % 90)
    syllable_hz = {"fast": 5.2, "balanced": 4.0, "slow": 3.0}.get(pacing, 4.0)

    samples = bytearray()
    for i in range(total_frames):
        t = i / sample_rate
        # Envelope with gentle fade-in / fade-out and syllable cadence modulation
        fade_in = min(1.0, t / 0.05)
        fade_out = min(1.0, max(0.0, (duration_ms / 1000.0 - t) / 0.08))
        cadence = 0.55 + 0.45 * max(0.0, math.sin(2.0 * math.pi * syllable_hz * t))
        wave_val = (
            0.55 * math.sin(2.0 * math.pi * base_freq * t)
            + 0.25 * math.sin(2.0 * math.pi * base_freq * 1.5 * t)
            + 0.12 * math.sin(2.0 * math.pi * base_freq * 2.0 * t)
        )
        amp = int(max(-1.0, min(1.0, wave_val * cadence * fade_in * fade_out * 0.45)) * 32767)
        samples.extend(struct.pack("<h", amp))

    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(samples))

    return {
        "audio_path": str(out),
        "duration_ms": duration_ms,
        "sample_rate": sample_rate,
        "bytes": out.stat().st_size,
    }


def generate_storyboard_frame(
    shot_id: str,
    visual_prompt: str,
    narration: str,
    output_path: str | Path,
    *,
    aspect_ratio: AspectRatio = "9:16",
    mood: str = "warm",
    scale: float = 0.5,
) -> dict[str, Any]:
    """Renders a stylized storyboard keyframe PNG (preview resolution for fast CI)."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    base_w, base_h = CANVAS_BY_RATIO.get(aspect_ratio, (720, 1280))
    width = max(160, int(base_w * scale))
    height = max(160, int(base_h * scale))
    top_rgb, bot_rgb = MOOD_PALETTES.get(mood, MOOD_PALETTES["warm"])

    if Image is not None and ImageDraw is not None:
        img = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(img)
        configured = os.environ.get("CUTFLOW_FONT_PATH")
        candidates = [Path(configured)] if configured else [
            Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/simhei.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")]
        font_path = next((p for p in candidates if p.is_file()), None)
        if configured and font_path is None:
            raise RuntimeError("CUTFLOW_FONT_PATH does not point to a readable font file.")
        font = ImageFont.truetype(str(font_path), max(12, width // 25)) if font_path else ImageFont.load_default()
        cjk_rendered = font_path is not None

        def text_lines(text: str, x: int, y: int, limit: int, color: tuple) -> None:
            if not cjk_rendered and any(ord(ch) > 127 for ch in text):
                text = "[CJK font unavailable; see PNG text metadata]"
            lines, line = [], ""
            for char in text:
                if draw.textbbox((0, 0), line + char, font=font)[2] > width - 2 * x:
                    lines.append(line)
                    line = char
                else:
                    line += char
            lines.append(line)
            for index, line in enumerate(lines[:limit]):
                if index == limit - 1 and len(lines) > limit:
                    line = line[:-1] + "…" if cjk_rendered else line[:-3] + "..."
                draw.text((x, y + index * (max(12, width // 25) + 5)), line, fill=color, font=font)
        for y in range(height):
            ratio = y / max(1, height - 1)
            r = int(top_rgb[0] * (1 - ratio) + bot_rgb[0] * ratio)
            g = int(top_rgb[1] * (1 - ratio) + bot_rgb[1] * ratio)
            b = int(top_rgb[2] * (1 - ratio) + bot_rgb[2] * ratio)
            draw.line([(0, y), (width, y)], fill=(r, g, b))

        # Rule-of-thirds safe framing guide + shot header card
        pad = max(12, width // 18)
        draw.rectangle([pad, pad, width - pad, height - pad], outline=(255, 255, 255), width=2)
        draw.rectangle([pad + 8, pad + 8, width - pad - 8, pad + 118], fill=(15, 23, 42))
        text_lines(f"CUTFLOW | {mood.upper()} | {aspect_ratio}", pad + 16, pad + 16, 1, (255, 255, 255))
        text_lines(visual_prompt, pad + 16, pad + 44, 3, (203, 213, 225))

        # Bottom subtitle safe-area indicator
        sub_top = int(height * 0.78)
        draw.rectangle([pad + 8, sub_top, width - pad - 8, height - pad - 12], fill=(15, 23, 42))
        text_lines(narration, pad + 16, sub_top + 14, 3, (250, 204, 21))

        metadata = PngImagePlugin.PngInfo()
        metadata.add_itxt("visual_prompt", visual_prompt)
        metadata.add_itxt("narration", narration)
        metadata.add_itxt("cjk_rendered", str(cjk_rendered).lower())
        img.save(out, format="PNG", pnginfo=metadata)
    else:  # pragma: no cover
        raise RuntimeError("Pillow is required for valid PNG rendering; install cutflow-agent[media].")

    return {
        "frame_path": str(out),
        "width": width,
        "height": height,
        "bytes": out.stat().st_size,
        "cjk_rendered": cjk_rendered,
    }


def compose_timeline_artifacts(
    draft: TimelineDraft,
    output_dir: str | Path,
    *,
    render_video: bool = True,
    preview_fps: int = 8,
) -> dict[str, Any]:
    """Exports draft_content.json, subtitles.srt, master_audio.wav, and preview.avi."""
    out_dir = Path(output_dir)
    # Check persisted inputs again after a HITL pause; missing media is a failed export.
    video_track = draft.get_track("video")
    for clip in video_track.clips if video_track else []:
        source = Path(clip.source_uri)
        if not source.is_file():
            raise FileNotFoundError(f"Missing storyboard frame for {clip.clip_id}")
        if Image is None:
            raise RuntimeError("Pillow is required to validate storyboard media.")
        with Image.open(source) as img:
            img.verify()
    audio_track = draft.get_track("audio")
    for clip in audio_track.clips if audio_track else []:
        source = Path(clip.source_uri)
        if not source.is_file():
            raise FileNotFoundError(f"Missing audio for {clip.clip_id}")
        with wave.open(str(source), "rb") as rf:
            if (rf.getnchannels(), rf.getsampwidth(), rf.getframerate(), rf.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError(f"Unsupported PCM format for {clip.clip_id}; expected mono 16-bit 16kHz.")
            raw = rf.readframes(rf.getnframes())
            if len(raw) != rf.getnframes() * 2 or len(raw) / 32 + 1 < clip.duration_ms:
                raise ValueError(f"Truncated or short audio for {clip.clip_id}")
    out_dir.mkdir(parents=True, exist_ok=True)

    import json

    draft_json_path = out_dir / "draft_content.json"
    draft_json_path.write_text(json.dumps(draft.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    srt_path = out_dir / "subtitles.srt"
    srt_content = TimelineCompiler.export_srt(draft)
    srt_path.write_text(srt_content, encoding="utf-8")

    # Concatenate WAV clips into a synchronized master audio track
    audio_track = draft.get_track("audio")
    master_wav_path = out_dir / "master_audio.wav"
    audio_written = False
    if audio_track and audio_track.clips:
        sample_rate = 16000
        total_samples = max(1, int(sample_rate * (draft.total_duration_ms / 1000.0)))
        buf = bytearray(total_samples * 2)
        for clip in audio_track.clips:
            src = Path(clip.source_uri)
            with wave.open(str(src), "rb") as rf:
                raw = rf.readframes(rf.getnframes())
            offset_bytes = int(sample_rate * (clip.start_ms / 1000.0)) * 2
            end_bytes = min(len(buf), offset_bytes + len(raw))
            if end_bytes > offset_bytes:
                buf[offset_bytes:end_bytes] = raw[: end_bytes - offset_bytes]
        with wave.open(str(master_wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(bytes(buf))
        audio_written = True

    video_path = out_dir / "preview.avi"
    video_frames_written = 0
    if render_video and (cv2 is None or np is None):
        raise RuntimeError("OpenCV and numpy are required for video rendering; install cutflow-agent[media].")
    if render_video and cv2 is not None and np is not None:
        video_track = draft.get_track("video")
        if video_track and video_track.clips:
            target_w = max(160, draft.canvas_width // 2)
            target_h = max(160, draft.canvas_height // 2)
            fourcc = cv2.VideoWriter_fourcc(*"MJPG")
            writer = cv2.VideoWriter(str(video_path), fourcc, float(preview_fps), (target_w, target_h))
            if not writer.isOpened():
                raise RuntimeError("Video encoder could not open output.")
            loaded_frames: list[tuple[Any, int]] = []
            for clip in video_track.clips:
                src = Path(clip.source_uri)
                frame = cv2.imread(str(src))
                if frame is None:
                    writer.release()
                    raise ValueError(f"Cannot decode storyboard frame for {clip.clip_id}")
                frame = cv2.resize(frame, (target_w, target_h))
                n_frames = max(2, int(round((clip.duration_ms / 1000.0) * preview_fps)))
                loaded_frames.append((frame, n_frames))

            for idx, (frame, n_frames) in enumerate(loaded_frames):
                next_frame = loaded_frames[idx + 1][0] if idx + 1 < len(loaded_frames) else None
                fade_len = min(3, n_frames // 3) if next_frame is not None else 0
                for f_i in range(n_frames):
                    if fade_len > 0 and f_i >= n_frames - fade_len and next_frame is not None:
                        alpha = (f_i - (n_frames - fade_len) + 1) / (fade_len + 1)
                        blended = cv2.addWeighted(frame, 1.0 - alpha, next_frame, alpha, 0.0)
                        writer.write(blended)
                    else:
                        writer.write(frame)
                    video_frames_written += 1
            writer.release()

    return {
        "draft_json_path": str(draft_json_path),
        "srt_path": str(srt_path),
        "master_audio_path": str(master_wav_path) if audio_written else None,
        "preview_video_path": str(video_path) if video_frames_written > 0 else None,
        "video_frames_written": video_frames_written,
        "total_duration_ms": draft.total_duration_ms,
    }
