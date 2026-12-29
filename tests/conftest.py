"""Shared test fixtures and synthetic FFmpeg clip generators."""

from __future__ import annotations

import subprocess
from pathlib import Path


def make_synthetic_clip(
    dest: Path,
    *,
    width: int = 640,
    height: int = 360,
    duration: float = 2.0,
    fps: int = 30,
    color: str = "navy",
    with_audio: bool = True,
    creation_time: str | None = None,
    rotate: int | None = None,
) -> Path:
    """Create a small synthetic video clip with FFmpeg for testing."""
    dest.parent.mkdir(parents=True, exist_ok=True)

    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={width}x{height}:d={duration}:r={fps}",
    ]
    if with_audio:
        cmd.extend(
            [
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:sample_rate=44100:duration={duration}",
            ]
        )

    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "64k"])
    else:
        cmd.append("-an")

    if creation_time is not None:
        cmd.extend(["-metadata", f"creation_time={creation_time}"])

    if rotate is not None:
        raw_dest = dest.with_suffix(f".raw{dest.suffix}")
        cmd.append(str(raw_dest))
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        try:
            remux_cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-display_rotation:v:0",
                str(rotate),
                "-i",
                str(raw_dest),
                "-c",
                "copy",
                str(dest),
            ]
            subprocess.run(remux_cmd, check=True, capture_output=True, text=True)
        finally:
            raw_dest.unlink(missing_ok=True)
        return dest

    cmd.append(str(dest))
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return dest
