"""Tests for media probing (ffprobe, rotation, dates) and scanner deduplication/merge."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from one_sec.manifest import Selection, load_manifest, save_manifest
from one_sec.media import extract_capture_date, probe_video
from one_sec.scanner import scan_inbox
from tests.conftest import make_synthetic_clip


def test_probe_landscape_portrait_rotated_and_silent(tmp_path: Path) -> None:
    landscape = make_synthetic_clip(
        tmp_path / "landscape.mp4", width=640, height=360, duration=2.0, with_audio=True
    )
    portrait = make_synthetic_clip(
        tmp_path / "portrait.mov", width=360, height=640, duration=1.5, with_audio=False
    )
    rotated = make_synthetic_clip(
        tmp_path / "rotated.mp4",
        width=640,
        height=360,
        duration=1.5,
        with_audio=True,
        rotate=90,
    )

    m_land = probe_video(landscape)
    assert m_land.width == 640
    assert m_land.height == 360
    assert m_land.has_audio is True
    assert 1.8 <= m_land.duration_sec <= 2.2

    m_port = probe_video(portrait)
    assert m_port.width == 360
    assert m_port.height == 640
    assert m_port.has_audio is False

    m_rot = probe_video(rotated)
    # 640x360 with 90-degree rotation displays as 360x640
    assert m_rot.width == 360
    assert m_rot.height == 640
    assert m_rot.rotation in (90, 270)


def test_capture_date_priority(tmp_path: Path) -> None:
    # 1. Container creation_time wins over filename & parent folder
    clip1 = make_synthetic_clip(
        tmp_path / "2025-01-01" / "2025-02-02_clip.mp4",
        creation_time="2026-07-15T12:00:00Z",
    )
    meta1 = probe_video(clip1)
    assert meta1.creation_time is not None
    day1, _ = extract_capture_date(clip1, meta1.creation_time, root_dir=tmp_path)
    assert day1 == "2026-07-15"

    # 2. Filename YYYY-MM-DD wins over parent folder and mtime when no creation_time
    clip2 = make_synthetic_clip(tmp_path / "2025-03-03" / "VID_2026-08-20_01.mp4")
    day2, _ = extract_capture_date(clip2, None, root_dir=tmp_path)
    assert day2 == "2026-08-20"

    # 3. Parent folder YYYY-MM-DD wins over mtime
    clip3 = make_synthetic_clip(tmp_path / "2026-09-10" / "IMG_0001.mp4")
    day3, _ = extract_capture_date(clip3, None, root_dir=tmp_path)
    assert day3 == "2026-09-10"

    # 4. Fallback to file mtime
    clip4 = make_synthetic_clip(tmp_path / "misc" / "IMG_0002.mp4")
    fixed_ts = datetime(2026, 5, 4, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(clip4, (fixed_ts, fixed_ts))
    day4, _ = extract_capture_date(clip4, None, root_dir=tmp_path)
    assert day4 == "2026-05-04"


def test_scan_dedup_and_non_destructive_merge(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"

    c1 = make_synthetic_clip(inbox / "2026-12-27" / "clip1.mp4", color="red")
    make_synthetic_clip(inbox / "2026-12-28" / "clip2.mov", color="green")
    make_synthetic_clip(inbox / "2026-12-28" / "clip3.mkv", color="blue")
    # Exact byte duplicate of clip1 under another filename
    shutil.copy2(c1, inbox / "2026-12-27" / "clip1_copy.mp4")
    # Non-video & hidden files should be ignored
    (inbox / "notes.txt").write_text("ignore me", encoding="utf-8")
    make_synthetic_clip(inbox / ".hidden" / "secret.mp4", color="white")

    res1 = scan_inbox(inbox, manifest_path)
    assert res1.scanned == 4
    assert res1.added == 3
    assert res1.skipped_duplicates == 1
    assert res1.days_total == 2
    assert res1.errors == []

    # Manually edit selection, note, and lock on 2026-12-27
    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-27"].selected = Selection(
        path="2026-12-27/clip1.mp4",
        start_sec=0.5,
        duration_sec=1.0,
        overlay_position="top_left",
        source="manual",
    )
    manifest.days["2026-12-27"].note = "Manual memory"
    manifest.days["2026-12-27"].locked = True
    save_manifest(manifest, manifest_path)

    # Add a new clip and re-scan
    make_synthetic_clip(inbox / "2026-12-29" / "clip4.m4v", color="yellow")
    res2 = scan_inbox(inbox, manifest_path)
    assert res2.added == 1
    assert res2.skipped_duplicates == 4
    assert res2.days_total == 3

    reloaded = load_manifest(manifest_path)
    assert reloaded.days["2026-12-27"].locked is True
    assert reloaded.days["2026-12-27"].note == "Manual memory"
    assert reloaded.days["2026-12-27"].selected is not None
    assert reloaded.days["2026-12-27"].selected.source == "manual"
    assert len(reloaded.days["2026-12-28"].candidates) == 2
    assert len(reloaded.days["2026-12-29"].candidates) == 1


def test_quicktime_creationdate_wins_over_export_creation_time(
    tmp_path: Path, monkeypatch
) -> None:
    """Apple Photos exports overwrite creation_time; quicktime.creationdate must win."""
    import json
    import subprocess

    dummy = tmp_path / "IMG_1037.MOV"
    dummy.write_bytes(b"fake")

    fake_payload = {
        "streams": [
            {
                "codec_type": "video",
                "width": 1080,
                "height": 1920,
                "duration": "4.167",
                "tags": {"creation_time": "2026-12-29T04:32:20.000000Z"},
            },
            {"codec_type": "audio"},
        ],
        "format": {
            "duration": "4.167",
            "tags": {
                "creation_time": "2026-12-29T04:32:20.000000Z",
                "com.apple.quicktime.creationdate": "2026-11-05T19:14:45-0800",
            },
        },
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=json.dumps(fake_payload), stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    meta = probe_video(dummy)
    assert meta.creation_time is not None
    day, _ = extract_capture_date(dummy, meta.creation_time, root_dir=tmp_path)
    assert day == "2026-11-05"


def test_scan_sidecar_caption_import_normalization_truncation_and_precedence(
    tmp_path: Path,
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"

    # Day 1: valid multi-line sidecar -> whitespace collapsed
    clip1 = make_synthetic_clip(inbox / "2026-12-25" / "morning.mp4", color="red")
    clip1.with_suffix(".txt").write_text("  Coffee   by\n\tthe   window  \n", encoding="utf-8")

    # Day 2: >60-char sidecar -> normalized and truncated to 60 chars
    clip2 = make_synthetic_clip(inbox / "2026-12-26" / "long_note.mov", color="green")
    clip2.with_suffix(".txt").write_text("X" * 85, encoding="utf-8")

    # Day 3: whitespace-only sidecar -> ignored (note stays None)
    clip3 = make_synthetic_clip(inbox / "2026-12-27" / "empty_note.mp4", color="blue")
    clip3.with_suffix(".txt").write_text("   \n\t  ", encoding="utf-8")

    res = scan_inbox(inbox, manifest_path)
    assert res.scanned == 3  # .txt sidecars are never treated as videos
    assert res.added == 3
    assert res.errors == []

    manifest = load_manifest(manifest_path)
    assert manifest.days["2026-12-25"].note == "Coffee by the window"
    assert manifest.days["2026-12-26"].note == "X" * 60
    assert manifest.days["2026-12-27"].note is None

    # Manually edit Day 1's note (unlocked) and add a new clip with a competing sidecar
    manifest.days["2026-12-25"].note = "Manual override wins"
    save_manifest(manifest, manifest_path)

    clip1b = make_synthetic_clip(inbox / "2026-12-25" / "evening.mp4", color="yellow")
    clip1b.with_suffix(".txt").write_text("Competing sidecar caption", encoding="utf-8")

    # Also add a delayed sidecar for Day 3 (which currently has note=None)
    clip3.with_suffix(".txt").write_text("Late sidecar caption", encoding="utf-8")

    res2 = scan_inbox(inbox, manifest_path)
    assert res2.added == 1
    assert res2.errors == []

    reloaded = load_manifest(manifest_path)
    # Existing manual note must NEVER be overwritten
    assert reloaded.days["2026-12-25"].note == "Manual override wins"
    # Delayed sidecar populates previously empty note
    assert reloaded.days["2026-12-27"].note == "Late sidecar caption"
