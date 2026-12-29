"""Tests for Gemini AI-in-the-loop selector with mocked client."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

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


def test_select_multi_clip_clamping_cleanup_and_ai_note(tmp_path: Path) -> None:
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

    res = select_days(manifest_path, ai_note=False, client=client)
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
    res2 = select_days(manifest_path, ai_note=True, force=True, client=client2)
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

    client = _FakeClient(
        [
            {
                "selected_index": 0,
                "start_sec": 0.3,
                "overlay_position": "bottom_left",
                "reason": "Short moment",
                "note": None,
            }
        ]
    )

    with caplog.at_level(logging.WARNING):
        res = select_days(manifest_path, client=client)

    assert res.selected == 1
    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.start_sec == 0.0
    assert 0.4 <= day.selected.duration_sec < 1.0
    assert any("shorter than 1.0s" in rec.message for rec in caplog.records)


def test_select_respects_locked_and_persists_partial_success(tmp_path: Path) -> None:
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

    res = select_days(manifest_path, force=True, client=client)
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


def test_select_requires_api_key_when_no_client_injected(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "d1.mp4", color="red")
    scan_inbox(inbox, manifest_path)

    with pytest.raises(SelectorError, match="GEMINI_API_KEY"):
        select_days(manifest_path, api_key=None)
