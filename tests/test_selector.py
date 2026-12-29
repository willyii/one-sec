"""Tests for Gemini AI-in-the-loop selector (RFC-0001 & RFC-0002)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from one_sec.cli import main as cli_main
from one_sec.config import load_config
from one_sec.manifest import Selection, load_manifest, save_manifest
from one_sec.scanner import scan_inbox
from one_sec.selector import SelectorError, select_days
from tests.conftest import make_synthetic_clip


@dataclass
class _FakeUploadedFile:
    name: str
    state: str = "ACTIVE"


@dataclass
class _FakeResponse:
    text: str
    parsed: Any = None


class _FakeFilesAPI:
    def __init__(self, *, processing_first: bool = False) -> None:
        self.uploaded: list[str] = []
        self.deleted: list[str] = []
        self._counter = 0
        self._processing_first = processing_first

    def upload(self, *, file: str) -> _FakeUploadedFile:
        self._counter += 1
        name = f"files/mock-{self._counter}"
        self.uploaded.append(name)
        state = "PROCESSING" if self._processing_first else "ACTIVE"
        return _FakeUploadedFile(name=name, state=state)

    def get(self, *, name: str) -> _FakeUploadedFile:
        return _FakeUploadedFile(name=name, state="ACTIVE")

    def delete(self, *, name: str) -> None:
        self.deleted.append(name)


class _FakeModelsAPI:
    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
        self.calls.append({"model": model, "contents": contents, "config": config})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _FakeResponse(text=json.dumps(nxt))


class _FakeClient:
    def __init__(
        self,
        responses: list[dict[str, Any] | Exception],
        *,
        processing_first: bool = False,
    ) -> None:
        self.files = _FakeFilesAPI(processing_first=processing_first)
        self.models = _FakeModelsAPI(responses)


# --- RFC-0001 legacy `--mode video` backwards-compatibility tests ---


def test_select_video_mode_multi_clip_clamping_cleanup_and_ai_note(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"

    make_synthetic_clip(inbox / "2026-12-28" / "a.mp4", duration=2.0, color="red")
    make_synthetic_clip(inbox / "2026-12-28" / "b.mp4", duration=3.0, color="blue")
    scan_inbox(inbox, manifest_path)

    client = _FakeClient(
        [
            {
                "selected_index": 1,
                "start_sec": 99.0,  # exceeds duration - 1.0, must be clamped
                "overlay_position": "top_right",
                "reason": "Clear motion on second clip",
                "note": "Should be ignored when ai_note is False",
            }
        ],
        processing_first=True,
    )

    res = select_days(manifest_path, ai_note=False, client=client, mode="video")
    assert res.selected == 1
    assert res.skipped == 0
    assert res.errors == []
    # Both uploaded files were cleaned up in finally
    assert len(client.files.uploaded) == 2
    assert set(client.files.deleted) == set(client.files.uploaded)

    manifest = load_manifest(manifest_path)
    day = manifest.days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.path == "2026-12-28/b.mp4"
    assert day.selected.start_sec <= 2.1  # clamped to duration - 1.0 (~2.0)
    assert day.selected.duration_sec == 1.0
    assert day.selected.overlay_position == "top_right"
    assert day.selected.source == "ai"
    assert day.note is None  # ai_note=False must NOT set note

    # Now run with --force and --ai-note; note must be capped at 60 chars
    long_note = "A" * 80
    client2 = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": -5.0,  # negative clamped to 0.0
                "overlay_position": "bottom_right",
                "reason": "Bright opening frame",
                "note": long_note,
            }
        ]
    )
    res2 = select_days(manifest_path, ai_note=True, force=True, client=client2, mode="video")
    assert res2.selected == 1
    manifest2 = load_manifest(manifest_path)
    assert manifest2.days["2026-12-28"].selected is not None
    assert manifest2.days["2026-12-28"].selected.start_sec == 0.0
    assert manifest2.days["2026-12-28"].note == "A" * 60


def test_select_short_clip_warns_and_uses_full_duration(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "short.mp4", duration=0.5, color="green")
    scan_inbox(inbox, manifest_path)

    with caplog.at_level(logging.WARNING):
        res = select_days(manifest_path, api_key=None)

    assert res.selected == 1
    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.start_sec == 0.0
    assert 0.4 <= day.selected.duration_sec < 1.0
    assert day.selected.source == "auto"
    assert any("shorter than 1.0s" in rec.message for rec in caplog.records)


def test_select_video_mode_respects_locked_and_persists_partial_success(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-26" / "d1.mp4", color="red")
    make_synthetic_clip(inbox / "2026-12-27" / "d2.mp4", color="green")
    make_synthetic_clip(inbox / "2026-12-28" / "d3.mp4", color="blue")
    make_synthetic_clip(inbox / "2026-12-29" / "d4.mp4", color="yellow")
    scan_inbox(inbox, manifest_path)

    # Lock day 1 with manual selection
    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-26"].selected = Selection(
        path="2026-12-26/d1.mp4", start_sec=0.2, source="manual"
    )
    manifest.days["2026-12-26"].locked = True
    save_manifest(manifest, manifest_path)

    client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 0.4,
                "overlay_position": "bottom_left",
                "reason": "Day 2 ok",
                "note": None,
            },
            RuntimeError("Simulated Gemini quota error"),
            {
                "selected_index": 0,
                "start_sec": 0.5,
                "overlay_position": "top_left",
                "reason": "Day 4 ok",
                "note": None,
            },
        ]
    )

    res = select_days(manifest_path, force=True, client=client, mode="video", workers=1)
    assert res.skipped == 1  # locked day 2026-12-26
    assert res.selected == 2  # 2026-12-27 and 2026-12-29
    assert len(res.errors) == 1
    assert res.errors[0][0] == "2026-12-28"
    # Even the failed day's uploaded file must have been cleaned up
    assert len(client.files.uploaded) == 3
    assert set(client.files.deleted) == set(client.files.uploaded)

    reloaded = load_manifest(manifest_path)
    assert reloaded.days["2026-12-26"].selected is not None
    assert reloaded.days["2026-12-26"].selected.source == "manual"
    assert reloaded.days["2026-12-27"].selected is not None
    assert reloaded.days["2026-12-28"].selected is None
    assert reloaded.days["2026-12-29"].selected is not None


# --- RFC-0002 Tier 1 (Zero-Token Fast Path) & Lazy API Key Tests ---


def test_fast_path_zero_tokens_without_api_key(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "clip.mp4", duration=1.8, color="navy")
    scan_inbox(inbox, manifest_path)

    # No api_key and no client: must succeed with zero Gemini calls
    res = select_days(manifest_path, api_key=None, mode="auto")
    assert res.selected == 1
    assert res.skipped == 0
    assert res.errors == []

    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.path == "2026-12-28/clip.mp4"
    assert day.selected.source == "auto"
    assert day.selected.overlay_position == "bottom_left"
    assert day.selected.duration_sec == 1.0
    assert 0.35 <= day.selected.start_sec <= 0.45  # (1.8 - 1.0) / 2 = 0.4
    assert day.selected.ai_reason == "Short single clip (<= 2.0s); auto-centered without LLM."
    assert day.note is None


def test_select_requires_api_key_when_day_needs_gemini(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "long.mp4", duration=3.0, color="red")
    scan_inbox(inbox, manifest_path)

    with pytest.raises(SelectorError, match="GEMINI_API_KEY"):
        select_days(manifest_path, api_key=None, mode="auto")

    # Even a short clip requires GEMINI_API_KEY when --ai-note or --mode video is requested
    short_inbox = tmp_path / "short_inbox"
    short_manifest = tmp_path / "short_manifest.json"
    make_synthetic_clip(short_inbox / "2026-12-28" / "short.mp4", duration=1.5, color="blue")
    scan_inbox(short_inbox, short_manifest)

    with pytest.raises(SelectorError, match="GEMINI_API_KEY"):
        select_days(short_manifest, api_key=None, ai_note=True, mode="auto")

    with pytest.raises(SelectorError, match="GEMINI_API_KEY"):
        select_days(short_manifest, api_key=None, mode="video")


# --- RFC-0002 Short Clip + `--ai-note` Single-Frame Inline Path ---


def test_short_clip_with_ai_note_sends_single_inline_jpeg(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "short.mp4", duration=1.6, color="teal")
    scan_inbox(inbox, manifest_path)

    client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 0.3,
                "overlay_position": "top_left",
                "reason": "Centered portrait frame",
                "note": "   Quick coffee break   ",
            }
        ]
    )

    res = select_days(manifest_path, ai_note=True, client=client, mode="auto")
    assert res.selected == 1
    assert res.errors == []
    assert client.files.uploaded == []  # NO File API upload!
    assert len(client.models.calls) == 1

    contents = client.models.calls[0]["contents"]
    assert len(contents) == 2  # 1 inline JPEG Part + 1 text prompt
    inline = getattr(contents[0], "inline_data", None)
    assert inline is not None
    assert inline.mime_type == "image/jpeg"
    assert len(inline.data) > 0

    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.source == "ai"
    assert day.selected.overlay_position == "top_left"
    assert day.selected.duration_sec == 1.0
    assert 0.25 <= day.selected.start_sec <= 0.35
    assert day.note == "Quick coffee break"


# --- RFC-0002 Tier 2 (Contact-Sheet Inline Selection) ---


def test_contact_sheet_inline_selection_skips_file_upload(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"

    # Day 1: single clip > 2.0s -> contact sheet
    make_synthetic_clip(inbox / "2026-12-27" / "long.mp4", duration=3.5, color="navy")
    # Day 2: multi-clip day (both <= 2.0s) -> contact sheets for both
    make_synthetic_clip(inbox / "2026-12-28" / "a.mp4", duration=1.5, color="red")
    make_synthetic_clip(inbox / "2026-12-28" / "b.mp4", duration=2.0, color="green")
    # Day 3: single clip <= 2.0s -> fast path (0 Gemini calls!)
    make_synthetic_clip(inbox / "2026-12-29" / "tiny.mp4", duration=1.4, color="purple")
    scan_inbox(inbox, manifest_path)

    client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 2.0,
                "overlay_position": "bottom_right",
                "reason": "Best moment at 2.0s tile",
                "note": None,
            },
            {
                "selected_index": 1,
                "start_sec": 99.0,  # clamped to ~1.0
                "overlay_position": "top_right",
                "reason": "Second clip has better framing",
                "note": None,
            },
        ]
    )

    res = select_days(manifest_path, client=client, mode="auto")
    assert res.selected == 3
    assert res.errors == []
    assert client.files.uploaded == []  # NO File API uploads!
    assert len(client.models.calls) == 2  # Only Day 1 and Day 2 called Gemini

    # Day 1 call: 1 contact-sheet JPEG + prompt
    d1_contents = client.models.calls[0]["contents"]
    assert len(d1_contents) == 2
    assert d1_contents[0].inline_data.mime_type == "image/jpeg"

    # Day 2 call: 2 contact-sheet JPEGs + prompt
    d2_contents = client.models.calls[1]["contents"]
    assert len(d2_contents) == 3
    assert d2_contents[0].inline_data.mime_type == "image/jpeg"
    assert d2_contents[1].inline_data.mime_type == "image/jpeg"

    manifest = load_manifest(manifest_path)
    assert manifest.days["2026-12-27"].selected is not None
    assert manifest.days["2026-12-27"].selected.source == "ai"
    assert manifest.days["2026-12-27"].selected.start_sec == 2.0

    assert manifest.days["2026-12-28"].selected is not None
    assert manifest.days["2026-12-28"].selected.path == "2026-12-28/b.mp4"
    assert manifest.days["2026-12-28"].selected.start_sec <= 1.1
    assert manifest.days["2026-12-28"].selected.source == "ai"

    assert manifest.days["2026-12-29"].selected is not None
    assert manifest.days["2026-12-29"].selected.source == "auto"


def test_contact_sheet_mode_forces_gemini_on_short_clip(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "short.mp4", duration=1.5, color="blue")
    scan_inbox(inbox, manifest_path)

    client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 0.2,
                "overlay_position": "bottom_left",
                "reason": "Forced contact sheet",
                "note": None,
            }
        ]
    )

    res = select_days(manifest_path, client=client, mode="contact-sheet")
    assert res.selected == 1
    assert client.files.uploaded == []
    assert len(client.models.calls) == 1
    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.source == "ai"


# --- CLI flags & env var config tests ---


def test_cli_select_and_build_mode_and_short_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    out_path = tmp_path / "out" / "reel.mp4"
    cache_dir = tmp_path / "cache"

    # 2.4s clip exceeds default 2.0s threshold, but qualifies when --short-threshold 2.5 is passed
    make_synthetic_clip(inbox / "2026-12-28" / "clip.mp4", duration=2.4, color="navy")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ONE_SEC_SHORT_THRESHOLD_SEC", "3.0")

    cfg = load_config()
    assert cfg.short_threshold_sec == 3.0

    # End-to-end `one-sec build` with NO GEMINI_API_KEY succeeds via fast path!
    rc = cli_main(
        [
            "build",
            str(inbox),
            "--manifest",
            str(manifest_path),
            "--mode",
            "auto",
            "--short-threshold",
            "2.5",
            "--out",
            str(out_path),
            "--cache-dir",
            str(cache_dir),
        ]
    )
    assert rc == 0
    assert out_path.is_file()

    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.source == "auto"
    assert day.selected.ai_reason == "Short single clip (<= 2.5s); auto-centered without LLM."
