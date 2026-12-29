"""Tests for FFmpeg 16:9 renderer, overlays, audio mixing, caching, and CLI build."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from one_sec.cli import main as cli_main
from one_sec.manifest import Selection, load_manifest, save_manifest
from one_sec.media import probe_video
from one_sec.renderer import RenderError, _build_audio_filter, render_reel
from one_sec.scanner import scan_inbox
from tests.conftest import make_synthetic_clip


def _ffprobe_json(path: Path) -> dict:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_render_mixed_orientations_silent_short_overlays_and_cache(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "output" / "reel.mp4"

    # 1. Landscape 16:9 with audio
    make_synthetic_clip(
        inbox / "2026-12-26" / "land.mp4",
        width=640,
        height=360,
        duration=2.0,
        color="navy",
        with_audio=True,
    )
    # 2. Portrait 9:16 silent clip (no audio track)
    make_synthetic_clip(
        inbox / "2026-12-27" / "port_silent.mov",
        width=360,
        height=640,
        duration=2.0,
        color="darkgreen",
        with_audio=False,
    )
    # 3. Rotated 90-degree phone clip with audio
    make_synthetic_clip(
        inbox / "2026-12-28" / "rotated.mp4",
        width=640,
        height=360,
        duration=2.0,
        color="maroon",
        with_audio=True,
        rotate=90,
    )
    # 4. Short clip (< 1.0s) with audio
    make_synthetic_clip(
        inbox / "2026-12-29" / "short.mp4",
        width=480,
        height=480,
        duration=0.6,
        color="teal",
        with_audio=True,
    )

    scan_inbox(inbox, manifest_path)
    manifest = load_manifest(manifest_path)

    manifest.days["2026-12-26"].selected = Selection(
        path="2026-12-26/land.mp4",
        start_sec=0.5,
        duration_sec=1.0,
        overlay_position="bottom_left",
        source="manual",
    )
    manifest.days["2026-12-26"].note = "Evening 100%: 'coffee' & \"tea\" \\ 晚霞"

    manifest.days["2026-12-27"].selected = Selection(
        path="2026-12-27/port_silent.mov",
        start_sec=0.2,
        duration_sec=1.0,
        overlay_position="bottom_right",
        source="manual",
    )
    manifest.days["2026-12-27"].note = "Quiet walk"

    manifest.days["2026-12-28"].selected = Selection(
        path="2026-12-28/rotated.mp4",
        start_sec=0.3,
        duration_sec=1.0,
        overlay_position="top_left",
        source="manual",
    )

    manifest.days["2026-12-29"].selected = Selection(
        path="2026-12-29/short.mp4",
        start_sec=0.0,
        duration_sec=0.6,
        overlay_position="top_right",
        source="manual",
    )
    manifest.days["2026-12-29"].note = "Short clip!"
    save_manifest(manifest, manifest_path)

    res1 = render_reel(manifest_path, out_path, cache_dir=cache_dir)
    assert res1.days_rendered == 4
    assert res1.cache_hits == 0
    assert res1.cache_misses == 4
    assert out_path.is_file()

    # Probe output video & audio streams
    info = _ffprobe_json(out_path)
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    a_stream = next(s for s in info["streams"] if s["codec_type"] == "audio")

    assert v_stream["codec_name"] == "h264"
    assert v_stream["pix_fmt"] == "yuv420p"
    assert int(v_stream["width"]) == 1920
    assert int(v_stream["height"]) == 1080
    assert v_stream["r_frame_rate"] == "30/1"

    assert a_stream["codec_name"] == "aac"
    assert int(a_stream["sample_rate"]) == 48000
    assert int(a_stream["channels"]) == 2

    total_dur = float(info["format"]["duration"])
    assert 3.3 <= total_dur <= 4.0  # 1.0 + 1.0 + 1.0 + 0.6 = 3.6s

    # Second render should hit cache for all 4 days
    res2 = render_reel(manifest_path, out_path, cache_dir=cache_dir)
    assert res2.cache_hits == 4
    assert res2.cache_misses == 0

    # Changing one day's note invalidates only that day's cached segment
    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-27"].note = "Updated note"
    save_manifest(manifest, manifest_path)

    res3 = render_reel(manifest_path, out_path, cache_dir=cache_dir)
    assert res3.cache_hits == 3
    assert res3.cache_misses == 1

    # Date range filtering (--from / --to)
    sub_out = tmp_path / "output" / "subset.mp4"
    res_sub = render_reel(
        manifest_path,
        sub_out,
        date_from="2026-12-27",
        date_to="2026-12-28",
        cache_dir=cache_dir,
    )
    assert res_sub.days_rendered == 2
    assert res_sub.cache_hits == 2


def test_render_fails_fast_on_missing_source_file(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    clip = make_synthetic_clip(inbox / "2026-12-28" / "gone.mp4")
    scan_inbox(inbox, manifest_path)

    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-28"].selected = Selection(
        path="2026-12-28/gone.mp4", start_sec=0.0, duration_sec=1.0, source="manual"
    )
    save_manifest(manifest, manifest_path)

    clip.unlink()

    with pytest.raises(RenderError, match="2026-12-28"):
        render_reel(manifest_path, tmp_path / "out.mp4", cache_dir=tmp_path / "cache")


def test_cli_scan_and_render_end_to_end(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    out_path = tmp_path / "out" / "cli_reel.mp4"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(inbox / "2026-12-27" / "day1.mp4", width=640, height=360)
    make_synthetic_clip(inbox / "2026-12-28" / "day2.mov", width=360, height=640, with_audio=False)

    assert cli_main(["scan", str(inbox), "--manifest", str(manifest_path)]) == 0

    manifest = load_manifest(manifest_path)
    for day in manifest.days.values():
        day.selected = Selection(
            path=day.candidates[0].path,
            start_sec=0.0,
            duration_sec=1.0,
            source="manual",
        )
    save_manifest(manifest, manifest_path)

    rc = cli_main(
        [
            "render",
            "--manifest",
            str(manifest_path),
            "--out",
            str(out_path),
            "--cache-dir",
            str(cache_dir),
            "--workers",
            "1",
        ]
    )
    assert rc == 0
    assert out_path.is_file()


def test_cli_build_end_to_end_with_mocked_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_selector import _FakeClient

    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    out_path = tmp_path / "out" / "build_reel.mp4"
    cache_dir = tmp_path / "cache"

    # 3 days: day 1 landscape, day 2 has 2 clips (1 portrait), day 3 silent
    make_synthetic_clip(inbox / "2026-12-26" / "d1.mp4", width=640, height=360, color="navy")
    make_synthetic_clip(inbox / "2026-12-27" / "d2_a.mp4", width=640, height=360, color="red")
    make_synthetic_clip(inbox / "2026-12-27" / "d2_b.mov", width=360, height=640, color="green")
    make_synthetic_clip(
        inbox / "2026-12-28" / "d3_silent.mp4",
        width=360,
        height=640,
        color="purple",
        with_audio=False,
    )

    fake_client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 0.4,
                "overlay_position": "bottom_left",
                "reason": "Day 1 highlight",
                "note": "First day",
            },
            {
                "selected_index": 1,
                "start_sec": 0.5,
                "overlay_position": "top_right",
                "reason": "Day 2 portrait clip",
                "note": "Second day portrait",
            },
            {
                "selected_index": 0,
                "start_sec": 0.2,
                "overlay_position": "bottom_right",
                "reason": "Day 3 quiet scene",
                "note": "Third day",
            },
        ]
    )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("one_sec.selector._create_genai_client", lambda _key: fake_client)

    rc = cli_main(
        [
            "build",
            str(inbox),
            "--manifest",
            str(manifest_path),
            "--ai-note",
            "--out",
            str(out_path),
            "--cache-dir",
            str(cache_dir),
            "--workers",
            "1",
        ]
    )
    assert rc == 0
    assert out_path.is_file()

    info = _ffprobe_json(out_path)
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    a_stream = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert int(v_stream["width"]) == 1920
    assert int(v_stream["height"]) == 1080
    assert v_stream["r_frame_rate"] == "30/1"
    assert a_stream["codec_name"] == "aac"
    assert 2.7 <= float(info["format"]["duration"]) <= 3.3

    manifest = load_manifest(manifest_path)
    assert manifest.days["2026-12-27"].selected is not None
    assert manifest.days["2026-12-27"].selected.path == "2026-12-27/d2_b.mov"
    assert manifest.days["2026-12-27"].note == "Second day portrait"


@pytest.mark.parametrize(
    ("duration_sec", "expected_fade", "expected_fade_out_st"),
    [
        (0.08, 0.02, 0.06),
        (1.0, 0.03, 0.97),
        (1.4, 0.03, 1.37),
        (1.5, 0.045, 1.455),
        (2.0, 0.06, 1.94),
        (2.5, 0.06, 2.44),
        (3.0, 0.06, 2.94),
    ],
)
def test_build_audio_filter_fade_formula(
    duration_sec: float,
    expected_fade: float,
    expected_fade_out_st: float,
) -> None:
    audio_filter = _build_audio_filter(duration_sec=duration_sec, has_audio=True)
    assert f"afade=t=in:st=0:d={expected_fade:.4f}" in audio_filter
    assert f"afade=t=out:st={expected_fade_out_st:.4f}:d={expected_fade:.4f}" in audio_filter


def test_build_audio_filter_silent_clip() -> None:
    audio_filter = _build_audio_filter(duration_sec=2.0, has_audio=False)
    assert audio_filter.startswith("[1:a]atrim=0:2.000,")
    assert "afade=" not in audio_filter


def test_render_mixed_durations_and_duration_cache_invalidation(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    cache_dir = tmp_path / "cache"
    out_path = tmp_path / "output" / "mixed_durations.mp4"

    make_synthetic_clip(
        inbox / "2026-12-26" / "d1.mp4",
        width=640,
        height=360,
        duration=3.5,
        color="navy",
        with_audio=True,
    )
    make_synthetic_clip(
        inbox / "2026-12-27" / "d2.mp4",
        width=360,
        height=640,
        duration=3.5,
        color="darkgreen",
        with_audio=True,
    )
    make_synthetic_clip(
        inbox / "2026-12-28" / "d3.mp4",
        width=640,
        height=360,
        duration=3.5,
        color="maroon",
        with_audio=False,
    )

    scan_inbox(inbox, manifest_path)
    manifest = load_manifest(manifest_path)

    manifest.days["2026-12-26"].selected = Selection(
        path="2026-12-26/d1.mp4",
        start_sec=0.5,
        duration_sec=1.0,
        overlay_position="bottom_left",
        source="manual",
    )
    manifest.days["2026-12-27"].selected = Selection(
        path="2026-12-27/d2.mp4",
        start_sec=0.5,
        duration_sec=2.0,
        overlay_position="bottom_right",
        source="manual",
    )
    manifest.days["2026-12-28"].selected = Selection(
        path="2026-12-28/d3.mp4",
        start_sec=0.5,
        duration_sec=2.5,
        overlay_position="top_left",
        source="manual",
    )
    save_manifest(manifest, manifest_path)

    res1 = render_reel(manifest_path, out_path, cache_dir=cache_dir, workers=1)
    assert res1.days_rendered == 3
    assert res1.cache_hits == 0
    assert res1.cache_misses == 3
    assert out_path.is_file()

    meta = probe_video(out_path)
    assert meta.width == 1920
    assert meta.height == 1080
    assert meta.has_audio is True
    assert 5.2 <= meta.duration_sec <= 5.8  # 1.0 + 2.0 + 2.5 = 5.5s

    info = _ffprobe_json(out_path)
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v_stream["r_frame_rate"] == "30/1"

    # Re-rendering unchanged manifest hits all 3 cached segments
    res2 = render_reel(manifest_path, out_path, cache_dir=cache_dir, workers=1)
    assert res2.cache_hits == 3
    assert res2.cache_misses == 0

    # Editing one day's duration_sec invalidates only that day's cache entry
    manifest = load_manifest(manifest_path)
    assert manifest.days["2026-12-27"].selected is not None
    manifest.days["2026-12-27"].selected.duration_sec = 1.5
    save_manifest(manifest, manifest_path)

    res3 = render_reel(manifest_path, out_path, cache_dir=cache_dir, workers=1)
    assert res3.days_rendered == 3
    assert res3.cache_hits == 2
    assert res3.cache_misses == 1

    meta_updated = probe_video(out_path)
    assert 4.7 <= meta_updated.duration_sec <= 5.3  # 1.0 + 1.5 + 2.5 = 5.0s
