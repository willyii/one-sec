"""FFmpeg 16:9 normalization, blurred background fill, overlays, audio, caching, and concat."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from one_sec.config import DEFAULT_CACHE_DIR, DEFAULT_WORKERS, resolve_font_path
from one_sec.manifest import (
    DEFAULT_OVERLAY_POSITION,
    VALID_OVERLAY_POSITIONS,
    Candidate,
    DayEntry,
    load_manifest,
    resolve_inbox_dir,
)
from one_sec.media import probe_video
from one_sec.scanner import compute_sha256

logger = logging.getLogger(__name__)

TARGET_WIDTH = 1920
TARGET_HEIGHT = 1080
TARGET_FPS = 30
TARGET_AUDIO_RATE = 48000
RENDER_CACHE_VERSION = "v1"

_ASPECT_16_9 = 16.0 / 9.0
_ASPECT_TOLERANCE = 0.02
_MARGIN_X = 64
_MARGIN_Y = 56
_DATE_FONT_SIZE = 36
_NOTE_FONT_SIZE = 26
_LINE_GAP = 10


class RenderError(RuntimeError):
    """Raised when rendering or FFmpeg execution fails."""


@dataclass
class RenderResult:
    """Summary of a `one-sec render` run."""

    output_path: Path
    days_rendered: int
    cache_hits: int
    cache_misses: int


def _escape_ffmpeg_filter_value(value: str) -> str:
    """Escape a file path or option value for FFmpeg filtergraph single-quoted arguments."""
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace(",", "\\,")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _escape_concat_path(path: Path) -> str:
    """Escape an absolute path for FFmpeg concat demuxer `file '...'` syntax."""
    return str(path.resolve()).replace("'", "'\\''")


def _compute_segment_cache_key(
    *,
    day: DayEntry,
    source_sha256: str,
    width: int,
    height: int,
    has_audio: bool,
    font_path: str | None,
) -> str:
    assert day.selected is not None
    payload = {
        "v": RENDER_CACHE_VERSION,
        "date": day.date,
        "sha256": source_sha256,
        "start_sec": round(day.selected.start_sec, 3),
        "duration_sec": round(day.selected.duration_sec, 3),
        "overlay_position": day.selected.overlay_position,
        "note": day.note or "",
        "font_path": font_path or "",
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "target": f"{TARGET_WIDTH}x{TARGET_HEIGHT}@{TARGET_FPS}",
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _overlay_coords(position: str, has_note: bool) -> tuple[tuple[str, str], tuple[str, str] | None]:
    """Return ((date_x, date_y), (note_x, note_y) | None) FFmpeg drawtext expressions."""
    pos = position if position in VALID_OVERLAY_POSITIONS else DEFAULT_OVERLAY_POSITION
    is_right = pos.endswith("_right")
    is_top = pos.startswith("top_")

    x_expr = f"w-{_MARGIN_X}-tw" if is_right else str(_MARGIN_X)

    if not has_note:
        y_expr = str(_MARGIN_Y) if is_top else f"h-{_MARGIN_Y}-th"
        return (x_expr, y_expr), None

    if is_top:
        date_y = str(_MARGIN_Y)
        note_y = str(_MARGIN_Y + _DATE_FONT_SIZE + _LINE_GAP)
    else:
        note_y = f"h-{_MARGIN_Y}-th"
        date_y = f"h-{_MARGIN_Y}-{_NOTE_FONT_SIZE}-{_LINE_GAP}-th"

    return (x_expr, date_y), (x_expr, note_y)


def _build_drawtext_filter(
    *,
    textfile: Path,
    font_path: str | None,
    fontsize: int,
    fontcolor: str,
    x_expr: str,
    y_expr: str,
) -> str:
    parts: list[str] = []
    if font_path:
        parts.append(f"fontfile='{_escape_ffmpeg_filter_value(font_path)}'")
    parts.extend(
        [
            f"textfile='{_escape_ffmpeg_filter_value(str(textfile))}'",
            "expansion=none",
            f"fontsize={fontsize}",
            f"fontcolor={fontcolor}",
            "shadowcolor=black@0.65",
            "shadowx=2",
            "shadowy=2",
            f"x={x_expr}",
            f"y={y_expr}",
        ]
    )
    return "drawtext=" + ":".join(parts)


def _build_video_filter(
    *,
    width: int,
    height: int,
    overlay_position: str,
    date_textfile: Path,
    note_textfile: Path | None,
    font_path: str | None,
) -> str:
    is_16_9 = height > 0 and abs((width / height) - _ASPECT_16_9) < _ASPECT_TOLERANCE

    if is_16_9:
        base_chain = (
            f"[0:v]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},setsar=1,fps={TARGET_FPS}[vbase]"
        )
    else:
        base_chain = (
            "[0:v]split=2[bg][fg];"
            f"[bg]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},boxblur=luma_radius=30:luma_power=2,"
            "eq=brightness=-0.20:saturation=0.85[bg_blur];"
            f"[fg]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=decrease[fg_scaled];"
            f"[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={TARGET_FPS}[vbase]"
        )

    date_xy, note_xy = _overlay_coords(overlay_position, has_note=note_textfile is not None)
    date_draw = _build_drawtext_filter(
        textfile=date_textfile,
        font_path=font_path,
        fontsize=_DATE_FONT_SIZE,
        fontcolor="white@0.92",
        x_expr=date_xy[0],
        y_expr=date_xy[1],
    )

    if note_textfile is not None and note_xy is not None:
        note_draw = _build_drawtext_filter(
            textfile=note_textfile,
            font_path=font_path,
            fontsize=_NOTE_FONT_SIZE,
            fontcolor="white@0.82",
            x_expr=note_xy[0],
            y_expr=note_xy[1],
        )
        return f"{base_chain};[vbase]{date_draw},{note_draw}[vout]"

    return f"{base_chain};[vbase]{date_draw}[vout]"


def _build_audio_filter(*, duration_sec: float, has_audio: bool) -> str:
    dur = max(0.05, duration_sec)
    fade = min(0.06, dur * 0.03) if dur >= 1.5 else min(0.03, dur / 4.0)
    fade_out_st = max(0.0, dur - fade)

    if has_audio:
        return (
            f"[0:a]aresample={TARGET_AUDIO_RATE},aformat=channel_layouts=stereo,"
            f"apad=whole_dur={dur:.3f},atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,"
            f"afade=t=in:st=0:d={fade:.4f},afade=t=out:st={fade_out_st:.4f}:d={fade:.4f}[aout]"
        )

    return (
        f"[1:a]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
        f"aformat=sample_rates={TARGET_AUDIO_RATE}:channel_layouts=stereo[aout]"
    )


def _run_ffmpeg(cmd: list[str], context: str) -> None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RenderError("ffmpeg not found on PATH. Please install ffmpeg.") from exc

    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise RenderError(f"FFmpeg failed during {context}: {stderr}")


def _render_segment(
    *,
    source_path: Path,
    day: DayEntry,
    width: int,
    height: int,
    has_audio: bool,
    font_path: str | None,
    dest_path: Path,
) -> None:
    assert day.selected is not None
    sel = day.selected
    dur = sel.duration_sec
    date_label = day.date.replace("-", ".")
    note_label = day.note.strip() if day.note and day.note.strip() else None

    dest_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="one_sec_seg_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        date_file = tmp_dir / "date.txt"
        date_file.write_text(date_label, encoding="utf-8")

        note_file: Path | None = None
        if note_label:
            note_file = tmp_dir / "note.txt"
            note_file.write_text(note_label, encoding="utf-8")

        video_filter = _build_video_filter(
            width=width,
            height=height,
            overlay_position=sel.overlay_position,
            date_textfile=date_file,
            note_textfile=note_file,
            font_path=font_path,
        )
        audio_filter = _build_audio_filter(duration_sec=dur, has_audio=has_audio)
        filter_complex = f"{video_filter};{audio_filter}"

        tmp_out = dest_path.parent / f".{dest_path.name}.{os.getpid()}.tmp.mp4"
        cmd: list[str] = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{sel.start_sec:.3f}",
            "-i",
            str(source_path),
        ]
        if not has_audio:
            cmd.extend(
                [
                    "-f",
                    "lavfi",
                    "-t",
                    f"{dur:.3f}",
                    "-i",
                    f"anullsrc=channel_layout=stereo:sample_rate={TARGET_AUDIO_RATE}",
                ]
            )

        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-t",
                f"{dur:.3f}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(TARGET_FPS),
                "-crf",
                "20",
                "-preset",
                "fast",
                "-c:a",
                "aac",
                "-ar",
                str(TARGET_AUDIO_RATE),
                "-ac",
                "2",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(tmp_out),
            ]
        )

        try:
            _run_ffmpeg(cmd, context=f"segment render for {day.date}")
            os.replace(tmp_out, dest_path)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise


def _concat_segments(segments: list[Path], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.parent / f".{out_path.name}.{os.getpid()}.tmp.mp4"

    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="one_sec_concat_",
        suffix=".txt",
        delete=False,
    ) as handle:
        list_path = Path(handle.name)
        for seg in segments:
            handle.write(f"file '{_escape_concat_path(seg)}'\n")

    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(tmp_out),
        ]
        _run_ffmpeg(cmd, context="segment concatenation")
        os.replace(tmp_out, out_path)
    except Exception:
        tmp_out.unlink(missing_ok=True)
        raise
    finally:
        list_path.unlink(missing_ok=True)


def _find_candidate(day: DayEntry, rel_path: str) -> Candidate | None:
    for cand in day.candidates:
        if cand.path == rel_path:
            return cand
    return None


def render_reel(
    manifest_path: Path,
    out_path: Path,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    font_override: str | None = None,
    cache_dir: Path | None = None,
    workers: int = DEFAULT_WORKERS,
    on_progress: Callable[[str], None] | None = None,
) -> RenderResult:
    """Render all selected days (within optional date bounds) into a 16:9 30fps MP4."""
    manifest = load_manifest(manifest_path)
    inbox_dir = resolve_inbox_dir(manifest, manifest_path)
    resolved_cache_dir = cache_dir if cache_dir is not None else DEFAULT_CACHE_DIR
    font_path = resolve_font_path(override=font_override)

    selected_days: list[DayEntry] = []
    for date_key in sorted(manifest.days.keys()):
        if date_from is not None and date_key < date_from:
            continue
        if date_to is not None and date_key > date_to:
            continue
        day = manifest.days[date_key]
        if day.selected is not None:
            selected_days.append(day)

    if not selected_days:
        raise RenderError(
            "No selected days found to render. Run `one-sec select` or select clips in manifest.json."
        )

    # Pre-flight: fail fast if any source video is missing or moved.
    resolved_sources: list[tuple[DayEntry, Path]] = []
    for day in selected_days:
        assert day.selected is not None
        source_path = inbox_dir / day.selected.path
        if not source_path.is_file():
            raise RenderError(
                f"Missing source video for {day.date}: {source_path} "
                f"(manifest path: {day.selected.path})"
            )
        resolved_sources.append((day, source_path))

    segments: list[Path] = []
    pending_jobs: list[tuple[DayEntry, Path, int, int, bool, Path]] = []
    cache_hits = 0
    total_days = len(resolved_sources)

    for day, source_path in resolved_sources:
        assert day.selected is not None
        cand = _find_candidate(day, day.selected.path)
        if cand is not None:
            source_sha256 = cand.sha256
            width = cand.width
            height = cand.height
            has_audio = cand.has_audio
        else:
            meta = probe_video(source_path)
            source_sha256 = compute_sha256(source_path)
            width = meta.width
            height = meta.height
            has_audio = meta.has_audio

        cache_key = _compute_segment_cache_key(
            day=day,
            source_sha256=source_sha256,
            width=width,
            height=height,
            has_audio=has_audio,
            font_path=font_path,
        )
        segment_path = resolved_cache_dir / f"{day.date}_{cache_key[:16]}.mp4"
        segments.append(segment_path)

        if segment_path.is_file() and segment_path.stat().st_size > 0:
            cache_hits += 1
            if on_progress:
                on_progress(f"  [render {cache_hits}/{total_days}] {day.date} (cached)")
        else:
            pending_jobs.append((day, source_path, width, height, has_audio, segment_path))

    cache_misses = len(pending_jobs)
    done_count = cache_hits

    if pending_jobs:
        effective_workers = max(1, min(workers, len(pending_jobs)))

        def _do_render(job: tuple[DayEntry, Path, int, int, bool, Path]) -> str:
            day, source_path, width, height, has_audio, segment_path = job
            assert day.selected is not None
            if on_progress:
                on_progress(f"  [render] rendering {day.date} ({day.selected.path})...")
            _render_segment(
                source_path=source_path,
                day=day,
                width=width,
                height=height,
                has_audio=has_audio,
                font_path=font_path,
                dest_path=segment_path,
            )
            return day.date

        if effective_workers == 1:
            for job in pending_jobs:
                day_date = _do_render(job)
                done_count += 1
                if on_progress:
                    on_progress(f"  [render {done_count}/{total_days}] {day_date} done")
        else:
            with ThreadPoolExecutor(max_workers=effective_workers) as pool:
                futures = [pool.submit(_do_render, job) for job in pending_jobs]
                for future in as_completed(futures):
                    day_date = future.result()
                    done_count += 1
                    if on_progress:
                        on_progress(f"  [render {done_count}/{total_days}] {day_date} done")

    if on_progress:
        on_progress(f"  [render] concatenating {len(segments)} segment(s) -> {out_path}...")
    _concat_segments(segments, out_path)

    return RenderResult(
        output_path=out_path,
        days_rendered=len(segments),
        cache_hits=cache_hits,
        cache_misses=cache_misses,
    )
