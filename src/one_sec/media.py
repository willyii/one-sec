"""FFprobe metadata inspection, rotation handling, capture date extraction, and contact sheets."""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from one_sec.config import resolve_font_path

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".m4v", ".mkv"})

_DATE_PATTERN = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")

CONTACT_SHEET_TARGET_WIDTH = 1280
CONTACT_SHEET_LONG_CLIP_THRESHOLD_SEC = 20.0
CONTACT_SHEET_JPEG_QSCALE = 5  # ~80 JPEG quality in FFmpeg MJPEG encoder


class MediaError(RuntimeError):
    """Raised when ffprobe fails or a media file cannot be inspected."""


@dataclass(frozen=True)
class VideoMetadata:
    """Probed video stream metadata with rotation-adjusted display dimensions."""

    duration_sec: float
    width: int
    height: int
    rotation: int
    has_audio: bool
    creation_time: datetime | None


def _get_tag_ci(tags: dict[str, Any] | None, key: str) -> str | None:
    if not tags:
        return None
    target = key.lower()
    for k, v in tags.items():
        if str(k).lower() == target and v is not None:
            return str(v)
    return None


def _parse_iso_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    # Handle common container formats like "2026-12-28T18:14:02.000000Z"
    # or "2026-12-28 18:14:02"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        # Container creation_time without offset is UTC per ISO BMFF / QuickTime spec.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _extract_rotation(video_stream: dict[str, Any]) -> int:
    """Extract clockwise/display rotation degrees from stream tags or side data."""
    rotate_tag = _get_tag_ci(video_stream.get("tags"), "rotate")
    if rotate_tag is not None:
        try:
            return int(round(float(rotate_tag))) % 360
        except ValueError:
            pass

    for side_data in video_stream.get("side_data_list", []) or []:
        if "rotation" in side_data:
            try:
                return int(round(float(side_data["rotation"]))) % 360
            except (TypeError, ValueError):
                pass

    return 0


def probe_video(path: Path) -> VideoMetadata:
    """Inspect a video file using ffprobe and return rotation-aware metadata."""
    if not path.is_file():
        raise MediaError(f"Video file does not exist: {path}")

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MediaError("ffprobe not found on PATH. Please install ffmpeg.") from exc

    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise MediaError(f"ffprobe failed for {path}: {stderr}")

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MediaError(f"Invalid ffprobe JSON output for {path}: {exc}") from exc

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise MediaError(f"No video stream found in {path}")

    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    raw_duration = fmt.get("duration") or video_stream.get("duration")
    try:
        duration_sec = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise MediaError(f"Could not determine duration for {path}") from exc
    if duration_sec <= 0:
        raise MediaError(f"Non-positive duration ({duration_sec}) for {path}")

    try:
        width = int(video_stream["width"])
        height = int(video_stream["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaError(f"Could not determine dimensions for {path}") from exc

    rotation = _extract_rotation(video_stream)
    if abs(rotation) % 180 == 90:
        width, height = height, width

    # Prefer Apple QuickTime's original capture timestamp when present, because
    # Apple Photos exports overwrite generic `creation_time` with export time.
    creation_raw = (
        _get_tag_ci(fmt.get("tags"), "com.apple.quicktime.creationdate")
        or _get_tag_ci(video_stream.get("tags"), "com.apple.quicktime.creationdate")
        or _get_tag_ci(fmt.get("tags"), "creation_time")
        or _get_tag_ci(video_stream.get("tags"), "creation_time")
    )
    creation_time = _parse_iso_datetime(creation_raw)

    return VideoMetadata(
        duration_sec=round(duration_sec, 3),
        width=width,
        height=height,
        rotation=rotation,
        has_audio=has_audio,
        creation_time=creation_time,
    )


def _find_date_in_text(text: str) -> str | None:
    for match in _DATE_PATTERN.finditer(text):
        candidate = match.group(1)
        try:
            date.fromisoformat(candidate)
            return candidate
        except ValueError:
            continue
    return None


def extract_capture_date(
    path: Path,
    creation_time: datetime | None,
    *,
    root_dir: Path | None = None,
) -> tuple[str, str]:
    """Determine (YYYY-MM-DD, captured_at ISO-8601) using RFC-0001 priority.

    Priority:
      1. Container `creation_time` metadata (converted to local timezone)
      2. `YYYY-MM-DD` pattern in filename or parent folder
      3. File modification time (`mtime`, converted to local timezone)
    """
    local_tz = datetime.now().astimezone().tzinfo

    # 1. Container creation_time
    if creation_time is not None:
        local_dt = creation_time.astimezone(local_tz)
        return local_dt.strftime("%Y-%m-%d"), local_dt.isoformat(timespec="seconds")

    # 2. YYYY-MM-DD in filename or parent folder(s)
    date_in_name = _find_date_in_text(path.name)
    if date_in_name is not None:
        parsed = date.fromisoformat(date_in_name)
        dt = datetime(parsed.year, parsed.month, parsed.day, tzinfo=local_tz)
        return date_in_name, dt.isoformat(timespec="seconds")

    resolved_path = path.resolve()
    resolved_root = root_dir.resolve() if root_dir is not None else None
    for parent in resolved_path.parents:
        date_in_parent = _find_date_in_text(parent.name)
        if date_in_parent is not None:
            parsed = date.fromisoformat(date_in_parent)
            dt = datetime(parsed.year, parsed.month, parsed.day, tzinfo=local_tz)
            return date_in_parent, dt.isoformat(timespec="seconds")
        if resolved_root is not None and parent == resolved_root:
            break

    # 3. File mtime
    mtime_dt = datetime.fromtimestamp(path.stat().st_mtime).astimezone(local_tz)
    return mtime_dt.strftime("%Y-%m-%d"), mtime_dt.isoformat(timespec="seconds")


def _escape_ffmpeg_filter_value(value: str) -> str:
    """Escape a path or option value for FFmpeg filtergraph single-quoted arguments."""
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace(",", "\\,")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def compute_contact_sheet_layout(duration_sec: float) -> tuple[int, int, int]:
    """Compute adaptive (cols, rows, num_tiles) for a clip's contact sheet.

    - Clips <= 20s use up to a 3x3 grid (9 frames).
    - Clips > 20s use up to a 4x4 grid (16 frames).
    - Clamped so the sampling interval is >= 1.0s for shorter clips (at least 1 tile).
    """
    safe_dur = max(0.0, float(duration_sec))
    if safe_dur <= CONTACT_SHEET_LONG_CLIP_THRESHOLD_SEC:
        max_cols, max_tiles = 3, 9
    else:
        max_cols, max_tiles = 4, 16

    num_tiles = max(1, min(max_tiles, int(math.floor(safe_dur))))
    cols = min(max_cols, num_tiles)
    rows = math.ceil(num_tiles / cols)
    return cols, rows, num_tiles


def _build_contact_sheet_vf(
    *,
    duration_sec: float,
    cols: int,
    rows: int,
    num_tiles: int,
    target_width: int,
    font_path: str | None,
    include_timestamps: bool,
) -> str:
    """Build the FFmpeg -vf filter chain for a timestamped contact sheet.

    FFmpeg auto-rotates input video by default before applying `-vf`, so
    thumbnails from rotated phone footage are rendered right-side-up.
    """
    # Even integer tile width so the assembled grid is ~target_width pixels wide.
    tile_width = max(160, (target_width // cols) // 2 * 2)
    safe_dur = max(0.1, float(duration_sec))
    sample_fps = num_tiles / safe_dur

    filters: list[str] = [
        f"fps={sample_fps:.6f}",
        f"scale={tile_width}:-2",
    ]

    if include_timestamps:
        fontsize = max(16, min(28, tile_width // 16))
        dt_parts: list[str] = []
        if font_path:
            dt_parts.append(f"fontfile='{_escape_ffmpeg_filter_value(font_path)}'")
        # Format frame PTS as e.g. "04.5s"
        dt_parts.extend(
            [
                r"text='%{eif\:trunc(t)\:d\:2}.%{eif\:mod(trunc(t*10)\,10)\:d}s'",
                f"fontsize={fontsize}",
                "fontcolor=white",
                "box=1",
                "boxcolor=black@0.72",
                "boxborderw=4",
                "x=8",
                "y=8",
            ]
        )
        filters.append("drawtext=" + ":".join(dt_parts))

    filters.append(f"tile={cols}x{rows}")
    return ",".join(filters)


def _run_ffmpeg_media(cmd: list[str], context: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MediaError("ffmpeg not found on PATH. Please install ffmpeg.") from exc


def generate_contact_sheet(
    video_path: Path,
    duration_sec: float,
    out_path: Path,
    *,
    target_width: int = CONTACT_SHEET_TARGET_WIDTH,
    font_path: str | None = None,
    qscale: int = CONTACT_SHEET_JPEG_QSCALE,
) -> Path:
    """Generate a single compact timestamped JPEG contact sheet for `video_path`."""
    if not video_path.is_file():
        raise MediaError(f"Video file does not exist: {video_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cols, rows, num_tiles = compute_contact_sheet_layout(duration_sec)
    resolved_font = font_path if font_path is not None else resolve_font_path()

    def _run_with_timestamps(include_timestamps: bool) -> subprocess.CompletedProcess[str]:
        vf = _build_contact_sheet_vf(
            duration_sec=duration_sec,
            cols=cols,
            rows=rows,
            num_tiles=num_tiles,
            target_width=target_width,
            font_path=resolved_font,
            include_timestamps=include_timestamps,
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-q:v",
            str(qscale),
            str(out_path),
        ]
        return _run_ffmpeg_media(cmd, context=f"contact sheet for {video_path}")

    proc = _run_with_timestamps(include_timestamps=True)
    if proc.returncode != 0:
        logger.warning(
            "FFmpeg drawtext failed for contact sheet %s (%s); retrying without timestamp labels.",
            video_path,
            proc.stderr.strip() or f"exit code {proc.returncode}",
        )
        proc = _run_with_timestamps(include_timestamps=False)

    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise MediaError(f"Failed to generate contact sheet for {video_path}: {stderr}")

    return out_path


def extract_keyframe(
    video_path: Path,
    timestamp_sec: float,
    out_path: Path,
    *,
    target_width: int = CONTACT_SHEET_TARGET_WIDTH,
    qscale: int = CONTACT_SHEET_JPEG_QSCALE,
) -> Path:
    """Extract a single auto-rotated JPEG keyframe at `timestamp_sec`."""
    if not video_path.is_file():
        raise MediaError(f"Video file does not exist: {video_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ts = max(0.0, float(timestamp_sec))
    vf = f"scale='min({target_width},iw)':-2"

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{ts:.3f}",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-q:v",
        str(qscale),
        str(out_path),
    ]
    proc = _run_ffmpeg_media(cmd, context=f"keyframe extraction for {video_path}")

    # Fallback to start of clip if seeking near EOF produced no frame.
    if (proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0) and ts > 0.0:
        fallback_cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-q:v",
            str(qscale),
            str(out_path),
        ]
        proc = _run_ffmpeg_media(fallback_cmd, context=f"keyframe fallback for {video_path}")

    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise MediaError(f"Failed to extract keyframe for {video_path}: {stderr}")

    return out_path
