"""Tests for RFC-0005 monthly and yearly/YTD mobile reel delivery."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from one_sec.config import DEFAULT_ICLOUD_REELS_DIR, resolve_reels_dir
from one_sec.deliver import (
    DeliverError,
    DeliverState,
    PeriodSpec,
    compute_period_fingerprint,
    deliver_reels,
    deliver_state_path_for,
    discover_periods,
)
from one_sec.manifest import DayEntry, Manifest, Selection, load_manifest, save_manifest
from one_sec.media import probe_video
from one_sec.scanner import scan_inbox
from tests.conftest import make_synthetic_clip


def _ffprobe_fps(path: Path) -> str:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def test_resolve_reels_dir_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONE_SEC_REELS_DIR", raising=False)
    assert resolve_reels_dir() == DEFAULT_ICLOUD_REELS_DIR.expanduser()

    monkeypatch.setenv("ONE_SEC_REELS_DIR", "~/custom-one-sec-reels")
    assert resolve_reels_dir() == Path("~/custom-one-sec-reels").expanduser()

    override_dir = tmp_path / "override_reels"
    assert resolve_reels_dir(override_dir) == override_dir


def test_discover_periods_months_before_years_multi_year() -> None:
    manifest = Manifest(
        inbox_dir="inbox",
        days={
            "2025-12-30": DayEntry(
                date="2025-12-30",
                selected=Selection(path="a.mp4", start_sec=0.0, duration_sec=1.0, source="manual"),
            ),
            "2025-12-31": DayEntry(
                date="2025-12-31",
                selected=Selection(path="b.mp4", start_sec=0.0, duration_sec=1.0, source="manual"),
            ),
            "2026-01-02": DayEntry(
                date="2026-01-02",
                selected=Selection(path="c.mp4", start_sec=0.0, duration_sec=1.0, source="manual"),
            ),
            "2026-02-14": DayEntry(
                date="2026-02-14",
                selected=None,  # Unselected day must be ignored
            ),
            "2026-11-10": DayEntry(
                date="2026-11-10",
                selected=Selection(path="d.mp4", start_sec=0.0, duration_sec=1.0, source="manual"),
            ),
        },
    )

    periods = discover_periods(manifest)
    assert periods == [
        PeriodSpec(
            kind="month",
            label="2025-12",
            date_from="2025-12-01",
            date_to="2025-12-31",
            filename="2025-12.mp4",
            day_count=2,
        ),
        PeriodSpec(
            kind="month",
            label="2026-01",
            date_from="2026-01-01",
            date_to="2026-01-31",
            filename="2026-01.mp4",
            day_count=1,
        ),
        PeriodSpec(
            kind="month",
            label="2026-11",
            date_from="2026-11-01",
            date_to="2026-11-31",
            filename="2026-11.mp4",
            day_count=1,
        ),
        PeriodSpec(
            kind="year",
            label="2025",
            date_from="2025-01-01",
            date_to="2025-12-31",
            filename="2025.mp4",
            day_count=2,
        ),
        PeriodSpec(
            kind="year",
            label="2026",
            date_from="2026-01-01",
            date_to="2026-12-31",
            filename="2026.mp4",
            day_count=2,
        ),
    ]


def test_deliver_raises_when_no_selected_days(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    reels_dir = tmp_path / "reels"
    make_synthetic_clip(inbox / "2026-12-01" / "clip.mp4", duration=1.5)
    scan_inbox(inbox, manifest_path)

    with pytest.raises(DeliverError, match="No selected days"):
        deliver_reels(manifest_path, reels_dir, cache_dir=tmp_path / "cache")


def test_deliver_multi_month_and_yearly_end_to_end_incremental_and_recovery(
    tmp_path: Path,
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    reels_dir = tmp_path / "reels"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(inbox / "2026-11-15" / "nov.mp4", width=640, height=360, duration=1.5, color="navy")
    make_synthetic_clip(inbox / "2026-12-01" / "dec1.mp4", width=360, height=640, duration=1.5, color="darkgreen")
    make_synthetic_clip(inbox / "2026-12-20" / "dec2.mp4", width=640, height=360, duration=1.5, color="maroon")

    scan_inbox(inbox, manifest_path)
    manifest = load_manifest(manifest_path)
    for date_key, day in manifest.days.items():
        day.selected = Selection(
            path=day.candidates[0].path,
            start_sec=0.2,
            duration_sec=1.0,
            source="manual",
        )
    save_manifest(manifest, manifest_path)

    # 1. Initial delivery: 2026-11.mp4, 2026-12.mp4, 2026.mp4
    progress_lines: list[str] = []
    res1 = deliver_reels(
        manifest_path,
        reels_dir,
        cache_dir=cache_dir,
        workers=1,
        on_progress=progress_lines.append,
    )
    assert res1.months_delivered == 2
    assert res1.years_delivered == 1
    assert res1.skipped == []
    assert [p.name for p in res1.delivered] == ["2026-11.mp4", "2026-12.mp4", "2026.mp4"]

    # Verify playable 1920x1080 30fps MP4s and expected durations
    nov_meta = probe_video(reels_dir / "2026-11.mp4")
    dec_meta = probe_video(reels_dir / "2026-12.mp4")
    yr_meta = probe_video(reels_dir / "2026.mp4")

    for path, meta, expected_dur in (
        (reels_dir / "2026-11.mp4", nov_meta, 1.0),
        (reels_dir / "2026-12.mp4", dec_meta, 2.0),
        (reels_dir / "2026.mp4", yr_meta, 3.0),
    ):
        assert meta.width == 1920
        assert meta.height == 1080
        assert meta.has_audio is True
        assert _ffprobe_fps(path) == "30/1"
        assert expected_dur - 0.25 <= meta.duration_sec <= expected_dur + 0.25

    # Yearly render should have gotten 100% cache hits (only 3 cached segments created)
    cached_segments = list(cache_dir.glob("*.mp4"))
    assert len(cached_segments) == 3

    # State file persisted beside manifest.json
    state_path = deliver_state_path_for(manifest_path)
    assert state_path.is_file()
    state = DeliverState.load(state_path)
    assert set(state.entries.keys()) == {"2026-11", "2026-12", "2026"}

    # 2. Second run with no changes skips all periods
    res2 = deliver_reels(manifest_path, reels_dir, cache_dir=cache_dir, workers=1)
    assert res2.delivered == []
    assert res2.months_delivered == 0
    assert res2.years_delivered == 0
    assert res2.skipped == ["2026-11", "2026-12", "2026"]

    # 3. Editing a day in 2026-12 rebuilds ONLY 2026-12.mp4 and 2026.mp4
    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-20"].note = "Winter solstice"
    save_manifest(manifest, manifest_path)

    res3 = deliver_reels(manifest_path, reels_dir, cache_dir=cache_dir, workers=1)
    assert [p.name for p in res3.delivered] == ["2026-12.mp4", "2026.mp4"]
    assert res3.months_delivered == 1
    assert res3.years_delivered == 1
    assert res3.skipped == ["2026-11"]

    # 4. Deleting 2026-11.mp4 restores ONLY 2026-11.mp4 automatically
    (reels_dir / "2026-11.mp4").unlink()
    res4 = deliver_reels(manifest_path, reels_dir, cache_dir=cache_dir, workers=1)
    assert [p.name for p in res4.delivered] == ["2026-11.mp4"]
    assert res4.months_delivered == 1
    assert res4.years_delivered == 0
    assert res4.skipped == ["2026-12", "2026"]
    assert (reels_dir / "2026-11.mp4").is_file()


def test_deliver_dry_run_and_force(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    reels_dir = tmp_path / "reels"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(inbox / "2026-12-28" / "clip.mp4", duration=1.5, color="teal")
    scan_inbox(inbox, manifest_path)
    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-28"].selected = Selection(
        path="2026-12-28/clip.mp4", start_sec=0.0, duration_sec=1.0, source="manual"
    )
    save_manifest(manifest, manifest_path)

    # Dry run creates no files and no state file
    res_dry = deliver_reels(
        manifest_path, reels_dir, cache_dir=cache_dir, workers=1, dry_run=True
    )
    assert [p.name for p in res_dry.delivered] == ["2026-12.mp4", "2026.mp4"]
    assert res_dry.months_delivered == 1
    assert res_dry.years_delivered == 1
    assert not reels_dir.exists()
    assert not deliver_state_path_for(manifest_path).exists()

    # Real run delivers both
    res_real = deliver_reels(manifest_path, reels_dir, cache_dir=cache_dir, workers=1)
    assert len(res_real.delivered) == 2
    assert (reels_dir / "2026-12.mp4").is_file()
    assert (reels_dir / "2026.mp4").is_file()

    # Force re-delivers all periods even when fingerprints match
    res_force = deliver_reels(
        manifest_path, reels_dir, cache_dir=cache_dir, workers=1, force=True
    )
    assert [p.name for p in res_force.delivered] == ["2026-12.mp4", "2026.mp4"]
    assert res_force.skipped == []


def test_compute_period_fingerprint_changes_on_font_or_selection_change() -> None:
    manifest = Manifest(
        inbox_dir="inbox",
        days={
            "2026-12-01": DayEntry(
                date="2026-12-01",
                selected=Selection(path="a.mp4", start_sec=0.1, duration_sec=1.0, source="manual"),
                note="hello",
            ),
        },
    )
    period = discover_periods(manifest)[0]
    fp1 = compute_period_fingerprint(manifest, period, font_path="/font/a.ttf")
    fp2 = compute_period_fingerprint(manifest, period, font_path="/font/b.ttf")
    assert fp1 != fp2

    manifest.days["2026-12-01"].note = "world"
    fp3 = compute_period_fingerprint(manifest, period, font_path="/font/a.ttf")
    assert fp1 != fp3
