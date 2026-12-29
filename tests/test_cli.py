"""CLI flag validation and RFC-0003 duration option tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from one_sec.cli import main as cli_main
from one_sec.ingest import ingest_state_path_for, lock_path_for, workspace_lock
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


def test_cli_sync_check_healthy_and_unhealthy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "inbox"
    src.mkdir()
    dst.mkdir()
    (src / "2026-12-28_clip.mp4").write_bytes(b"video-bytes")

    rc_ok = cli_main(
        [
            "sync",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--inbox",
            str(dst),
            "--check",
        ]
    )
    assert rc_ok == 0
    out_ok = capsys.readouterr().out
    assert "Sync preflight check passed." in out_ok

    # Add an evicted .icloud stub -> --check should exit 1 with actionable hint.
    (src / ".IMG_0001.MOV.icloud").write_bytes(b"stub")
    rc_warn = cli_main(
        [
            "sync",
            "--source",
            "icloud-drive",
            "--from-dir",
            str(src),
            "--inbox",
            str(dst),
            "--check",
        ]
    )
    assert rc_warn == 1
    captured = capsys.readouterr()
    assert "1 pending .icloud stub(s)" in captured.out
    assert "evicted .icloud stub" in captured.err


def test_cli_sync_dry_run_and_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    src.mkdir()
    (src / "2026-12-28_clip.mp4").write_bytes(b"video-bytes")
    (src / "2026-12-28_clip.txt").write_text("Sunny day", encoding="utf-8")

    rc_dry = cli_main(
        [
            "sync",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--inbox",
            str(dst),
            "--manifest",
            str(manifest_path),
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    assert "[dry-run] Sync complete" in capsys.readouterr().out
    assert not dst.exists()
    assert not ingest_state_path_for(manifest_path).exists()

    rc_real = cli_main(
        [
            "sync",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--inbox",
            str(dst),
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc_real == 0
    assert "1 fetched, 0 skipped" in capsys.readouterr().out
    assert (dst / "2026-12-28_clip.mp4").is_file()
    assert (dst / "2026-12-28_clip.txt").read_text(encoding="utf-8") == "Sunny day"

    # Repeat run skips cleanly.
    rc_repeat = cli_main(
        [
            "sync",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--inbox",
            str(dst),
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc_repeat == 0
    assert "0 fetched, 1 skipped" in capsys.readouterr().out

    # Concurrent lock contention returns exit code 1 with clear error.
    with workspace_lock(lock_path_for(manifest_path)):
        rc_locked = cli_main(
            [
                "sync",
                "--source",
                "folder",
                "--from-dir",
                str(src),
                "--inbox",
                str(dst),
                "--manifest",
                str(manifest_path),
            ]
        )
    assert rc_locked == 1
    assert "already running" in capsys.readouterr().err


def test_cli_build_sync_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "icloud_drop"
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    out_mp4 = tmp_path / "out" / "reel.mp4"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(src / "2026-12-28_120000_clip.mp4", duration=1.5, color="teal")

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ONE_SEC_SHORT_THRESHOLD_SEC", raising=False)

    rc = cli_main(
        [
            "build",
            str(inbox),
            "--sync",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--manifest",
            str(manifest_path),
            "--out",
            str(out_mp4),
            "--cache-dir",
            str(cache_dir),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "[sync] (folder) 1 fetched, 0 skipped" in out
    assert (inbox / "2026-12-28_120000_clip.mp4").is_file()
    assert out_mp4.is_file()
    assert "2026-12-28" in load_manifest(manifest_path).days


def test_cli_deliver_and_error_handling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inbox = tmp_path / "inbox"
    manifest_path = tmp_path / "manifest.json"
    reels_dir = tmp_path / "reels"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(inbox / "2026-12-28" / "clip.mp4", duration=1.5, color="navy")
    scan_inbox(inbox, manifest_path)

    # No selected days -> exits 1 with clear DeliverError
    rc_empty = cli_main(
        [
            "deliver",
            "--manifest",
            str(manifest_path),
            "--reels-dir",
            str(reels_dir),
            "--cache-dir",
            str(cache_dir),
        ]
    )
    assert rc_empty == 1
    assert "No selected days" in capsys.readouterr().err

    # Select the day and test --dry-run, deliver, repeat skip, and --force
    from one_sec.manifest import Selection, save_manifest

    manifest = load_manifest(manifest_path)
    manifest.days["2026-12-28"].selected = Selection(
        path="2026-12-28/clip.mp4", start_sec=0.0, duration_sec=1.0, source="manual"
    )
    save_manifest(manifest, manifest_path)

    rc_dry = cli_main(
        [
            "deliver",
            "--manifest",
            str(manifest_path),
            "--reels-dir",
            str(reels_dir),
            "--cache-dir",
            str(cache_dir),
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    assert "[dry-run] Delivery complete: 2 delivered" in capsys.readouterr().out
    assert not reels_dir.exists()

    rc_real = cli_main(
        [
            "deliver",
            "--manifest",
            str(manifest_path),
            "--reels-dir",
            str(reels_dir),
            "--cache-dir",
            str(cache_dir),
            "--workers",
            "1",
        ]
    )
    assert rc_real == 0
    assert "Delivery complete: 2 delivered (1 month(s), 1 year(s)), 0 skipped" in capsys.readouterr().out
    assert (reels_dir / "2026-12.mp4").is_file()
    assert (reels_dir / "2026.mp4").is_file()

    rc_skip = cli_main(
        [
            "deliver",
            "--manifest",
            str(manifest_path),
            "--reels-dir",
            str(reels_dir),
            "--cache-dir",
            str(cache_dir),
        ]
    )
    assert rc_skip == 0
    assert "0 delivered (0 month(s), 0 year(s)), 2 skipped" in capsys.readouterr().out

    rc_force = cli_main(
        [
            "deliver",
            "--manifest",
            str(manifest_path),
            "--reels-dir",
            str(reels_dir),
            "--cache-dir",
            str(cache_dir),
            "--force",
            "--workers",
            "1",
        ]
    )
    assert rc_force == 0
    assert "2 delivered (1 month(s), 1 year(s)), 0 skipped" in capsys.readouterr().out


def test_cli_build_sync_deliver_without_positional_inbox_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "icloud_drop"
    inbox = tmp_path / "inbox"
    reels_dir = tmp_path / "reels"
    manifest_path = tmp_path / "manifest.json"
    cache_dir = tmp_path / "cache"

    make_synthetic_clip(src / "2026-12-28_120000_clip.mp4", duration=1.5, color="teal")

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ONE_SEC_SHORT_THRESHOLD_SEC", raising=False)
    monkeypatch.setenv("ONE_SEC_INBOX_DIR", str(inbox))
    monkeypatch.setenv("ONE_SEC_REELS_DIR", str(reels_dir))

    # No positional inbox_dir and no --reels-dir: both resolved from env, no lock deadlock.
    rc = cli_main(
        [
            "build",
            "--sync",
            "--deliver",
            "--source",
            "folder",
            "--from-dir",
            str(src),
            "--manifest",
            str(manifest_path),
            "--cache-dir",
            str(cache_dir),
            "--workers",
            "1",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "[sync] (folder) 1 fetched, 0 skipped" in out
    assert "[deliver] 2 delivered (1 month(s), 1 year(s)), 0 skipped" in out
    assert (reels_dir / "2026-12.mp4").is_file()
    assert (reels_dir / "2026.mp4").is_file()
    assert not (tmp_path / "output" / "reel.mp4").exists()
