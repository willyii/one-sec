"""CLI flag validation and RFC-0003 duration option tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from one_sec.cli import main as cli_main
from one_sec.manifest import load_manifest
from one_sec.scanner import scan_inbox
from tests.conftest import make_synthetic_clip


def test_cli_rejects_clip_duration_combined_with_adaptive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest_path = tmp_path / "manifest.json"
    rc = cli_main(
        [
            "select",
            "--manifest",
            str(manifest_path),
            "--clip-duration",
            "2.0",
            "--adaptive",
        ]
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "Cannot combine --clip-duration with --adaptive" in err

    rc_build = cli_main(
        [
            "build",
            str(tmp_path / "inbox"),
            "--manifest",
            str(manifest_path),
            "--clip-duration",
            "2.0",
            "--adaptive",
        ]
    )
    assert rc_build == 1
    err_build = capsys.readouterr().err
    assert "Cannot combine --clip-duration with --adaptive" in err_build


@pytest.mark.parametrize(
    "extra_args, expected_substr",
    [
        (["--clip-duration", "0.2"], "clip_duration_sec"),
        (["--clip-duration", "5.5"], "clip_duration_sec"),
        (["--adaptive", "--min-duration", "0.2"], "min_duration_sec"),
        (["--adaptive", "--max-duration", "6.0"], "max_duration_sec"),
        (["--adaptive", "--min-duration", "3.0", "--max-duration", "1.5"], "min_duration_sec"),
    ],
)
def test_cli_rejects_invalid_duration_bounds(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra_args: list[str],
    expected_substr: str,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    rc = cli_main(["select", "--manifest", str(manifest_path), *extra_args])
    assert rc == 1
    err = capsys.readouterr().err
    assert expected_substr in err


def test_cli_render_does_not_accept_duration_flags(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["render", "--manifest", str(manifest_path), "--clip-duration", "2.0"])
    assert exc_info.value.code != 0


def test_cli_select_clip_duration_2s_end_to_end_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    make_synthetic_clip(inbox / "2026-12-28" / "clip.mp4", duration=2.6, color="navy")
    scan_inbox(inbox, manifest_path)

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ONE_SEC_SHORT_THRESHOLD_SEC", raising=False)

    rc = cli_main(
        [
            "select",
            "--manifest",
            str(manifest_path),
            "--clip-duration",
            "2.0",
        ]
    )
    assert rc == 0
    day = load_manifest(manifest_path).days["2026-12-28"]
    assert day.selected is not None
    assert day.selected.duration_sec == 2.0
    assert 0.25 <= day.selected.start_sec <= 0.35
    assert day.selected.source == "auto"
    assert day.selected.ai_reason == "Short single clip (<= 3.0s); auto-centered without LLM."
