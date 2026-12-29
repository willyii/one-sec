"""Tests for FFmpeg contact-sheet and keyframe generation (RFC-0002)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from one_sec.media import (
    MediaError,
    compute_contact_sheet_layout,
    extract_keyframe,
    generate_contact_sheet,
)
from tests.conftest import make_synthetic_clip


def _probe_image_dims(path: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    stream = next(s for s in payload["streams"] if s["codec_type"] == "video")
    return int(stream["width"]), int(stream["height"])


@pytest.mark.parametrize(
    ("duration_sec", "expected"),
    [
        (0.5, (1, 1, 1)),
        (1.0, (1, 1, 1)),
        (2.0, (2, 1, 2)),
        (5.5, (3, 2, 5)),
        (9.0, (3, 3, 9)),
        (20.0, (3, 3, 9)),
        (20.1, (4, 4, 16)),
        (300.0, (4, 4, 16)),
    ],
)
def test_compute_contact_sheet_layout(
    duration_sec: float, expected: tuple[int, int, int]
) -> None:
    assert compute_contact_sheet_layout(duration_sec) == expected


def test_generate_contact_sheet_short_long_portrait_and_rotated(tmp_path: Path) -> None:
    # 1. Short landscape clip (3.0s -> 3x1 grid, ~1280px wide)
    short_clip = make_synthetic_clip(
        tmp_path / "short.mp4", width=640, height=360, duration=3.0, color="navy"
    )
    short_sheet = generate_contact_sheet(short_clip, 3.0, tmp_path / "short.jpg")
    assert short_sheet.is_file()
    assert short_sheet.stat().st_size > 0
    sw, sh = _probe_image_dims(short_sheet)
    assert 1200 <= sw <= 1280
    assert sw > sh  # 3x1 landscape tiles

    # 2. Long landscape clip (> 20s -> 4x4 grid, ~1280px wide)
    long_clip = make_synthetic_clip(
        tmp_path / "long.mp4", width=320, height=180, duration=22.0, fps=5, color="darkgreen"
    )
    long_sheet = generate_contact_sheet(long_clip, 22.0, tmp_path / "long.jpg")
    assert long_sheet.is_file()
    lw, lh = _probe_image_dims(long_sheet)
    assert 1200 <= lw <= 1280
    # 4x4 grid of 16:9 tiles has overall 16:9 aspect ratio (~1280x720)
    assert 680 <= lh <= 740

    # 3. Portrait clip (360x640, 2.0s -> 2x1 grid of portrait tiles)
    portrait_clip = make_synthetic_clip(
        tmp_path / "portrait.mov", width=360, height=640, duration=2.0, color="teal"
    )
    portrait_sheet = generate_contact_sheet(portrait_clip, 2.0, tmp_path / "portrait.jpg")
    pw, ph = _probe_image_dims(portrait_sheet)
    assert 1200 <= pw <= 1280
    assert ph > 1000  # each portrait tile is taller than wide

    # 4. Rotated 90-degree phone clip (640x360 raw with rotate=90 -> 360x640 right-side-up)
    rotated_clip = make_synthetic_clip(
        tmp_path / "rotated.mp4",
        width=640,
        height=360,
        duration=1.5,
        color="maroon",
        rotate=90,
    )
    rotated_sheet = generate_contact_sheet(rotated_clip, 1.5, tmp_path / "rotated.jpg")
    rw, rh = _probe_image_dims(rotated_sheet)
    # 1x1 tile of auto-rotated portrait clip must be taller than wide
    assert rh > rw


def test_extract_keyframe_auto_rotates_and_handles_eof(tmp_path: Path) -> None:
    rotated_clip = make_synthetic_clip(
        tmp_path / "rot.mp4",
        width=640,
        height=360,
        duration=1.5,
        color="purple",
        rotate=90,
    )
    frame = extract_keyframe(rotated_clip, 0.75, tmp_path / "frame.jpg")
    assert frame.is_file()
    fw, fh = _probe_image_dims(frame)
    assert fh > fw  # auto-rotated to portrait

    # Missing file raises MediaError
    with pytest.raises(MediaError, match="does not exist"):
        extract_keyframe(tmp_path / "missing.mp4", 0.5, tmp_path / "out.jpg")
