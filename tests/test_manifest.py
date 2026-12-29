"""Tests for manifest schema v1, atomic persistence, protection rules, and config."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from one_sec.config import resolve_font_path
from one_sec.manifest import (
    DEFAULT_OVERLAY_POSITION,
    Candidate,
    DayEntry,
    Manifest,
    ManifestError,
    Selection,
    load_manifest,
    save_manifest,
)


def _sample_candidate(path: str = "2026-12-28/clip.mp4") -> Candidate:
    return Candidate(
        path=path,
        sha256="deadbeef" * 8,
        duration_sec=4.5,
        width=1080,
        height=1920,
        has_audio=True,
        captured_at="2026-12-28T18:14:02-08:00",
    )


def test_manifest_roundtrip_and_atomic_save(tmp_path: Path) -> None:
    manifest_path = tmp_path / "nested" / "manifest.json"
    manifest = Manifest(
        inbox_dir="./media/inbox",
        days={
            "2026-12-29": DayEntry(
                date="2026-12-29",
                candidates=[_sample_candidate("2026-12-29/b.mp4")],
                selected=Selection(
                    path="2026-12-29/b.mp4",
                    start_sec=0.3,
                    duration_sec=1.0,
                    overlay_position="bottom_left",
                    source="auto",
                    ai_reason="Short single clip (<= 2.0s); auto-centered without LLM.",
                ),
            ),
            "2026-12-28": DayEntry(
                date="2026-12-28",
                candidates=[_sample_candidate("2026-12-28/a.mp4")],
                selected=Selection(
                    path="2026-12-28/a.mp4",
                    start_sec=1.25,
                    duration_sec=1.0,
                    overlay_position="top_right",
                    source="ai",
                    ai_reason="Crisp motion",
                ),
                note="Sunset walk",
                locked=True,
            ),
        },
    )

    save_manifest(manifest, manifest_path)
    assert manifest_path.is_file()
    # No leftover temporary files
    assert list(manifest_path.parent.iterdir()) == [manifest_path]

    # Verify chronological ordering in serialized JSON
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert list(raw["days"].keys()) == ["2026-12-28", "2026-12-29"]
    assert raw["version"] == 1

    loaded = load_manifest(manifest_path)
    assert loaded.inbox_dir == "./media/inbox"
    assert loaded.days["2026-12-28"].locked is True
    assert loaded.days["2026-12-28"].note == "Sunset walk"
    assert loaded.days["2026-12-28"].selected is not None
    assert loaded.days["2026-12-28"].selected.overlay_position == "top_right"
    assert loaded.days["2026-12-29"].selected is not None
    assert loaded.days["2026-12-29"].selected.source == "auto"


def test_manifest_rejects_bad_version_and_json(tmp_path: Path) -> None:
    bad_ver = tmp_path / "bad_ver.json"
    bad_ver.write_text(json.dumps({"version": 99, "days": {}}), encoding="utf-8")
    with pytest.raises(ManifestError, match="Unsupported manifest version"):
        load_manifest(bad_ver)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ManifestError, match="Malformed JSON"):
        load_manifest(bad_json)


def test_invalid_overlay_position_defaults_to_bottom_left() -> None:
    sel = Selection.from_dict(
        {
            "path": "clip.mp4",
            "start_sec": 0.5,
            "overlay_position": "center_middle",
            "source": "ai",
        }
    )
    assert sel.overlay_position == DEFAULT_OVERLAY_POSITION


def test_day_protection_locked_and_manual() -> None:
    cand = _sample_candidate()

    unselected = DayEntry(date="2026-12-28", candidates=[cand])
    assert unselected.can_select(force=False) is True
    assert unselected.can_select(force=True) is True

    ai_selected = DayEntry(
        date="2026-12-28",
        candidates=[cand],
        selected=Selection(path=cand.path, start_sec=1.0, source="ai"),
        locked=False,
    )
    assert ai_selected.can_select(force=False) is False
    assert ai_selected.can_select(force=True) is True

    manual_unlocked = DayEntry(
        date="2026-12-28",
        candidates=[cand],
        selected=Selection(path=cand.path, start_sec=1.0, source="manual"),
        locked=False,
    )
    assert manual_unlocked.can_select(force=False) is False
    assert manual_unlocked.can_select(force=True) is True

    locked_day = DayEntry(
        date="2026-12-28",
        candidates=[cand],
        selected=Selection(path=cand.path, start_sec=1.0, source="manual"),
        locked=True,
    )
    assert locked_day.can_select(force=False) is False
    assert locked_day.can_select(force=True) is False


def test_font_resolution_override_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_font = tmp_path / "custom.ttf"
    fake_font.write_bytes(b"fake-font-data")

    assert resolve_font_path(override=str(fake_font)) == str(fake_font)

    monkeypatch.setenv("ONE_SEC_FONT", str(fake_font))
    assert resolve_font_path() == str(fake_font)

    # Missing override gracefully falls back without raising
    monkeypatch.delenv("ONE_SEC_FONT", raising=False)
    fallback = resolve_font_path(override=str(tmp_path / "does-not-exist.ttf"))
    assert fallback is None or Path(fallback).is_file()
