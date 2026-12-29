"""Tests for RFC-0004 ingestion adapters, state persistence, lockfile, and config resolvers."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from one_sec.config import (
    DEFAULT_ICLOUD_SYNC_DIR,
    DEFAULT_INBOX_DIR,
    DEFAULT_SYNC_SOURCE,
    resolve_inbox_dir,
    resolve_sync_dir,
    resolve_sync_source,
)
from one_sec.ingest import (
    FolderIngestAdapter,
    IngestLockError,
    IngestState,
    ingest_state_path_for,
    lock_path_for,
    sync_inbox,
    workspace_lock,
)


def _write_dummy_video(path: Path, content: bytes = b"fake-video-bytes-0123456789") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_sync_stages_videos_and_sidecars_atomically_and_is_idempotent(tmp_path: Path) -> None:
    src = tmp_path / "icloud_inbox"
    dst = tmp_path / "local_inbox"
    manifest = tmp_path / "manifest.json"

    vid1 = _write_dummy_video(src / "2026-12-28_100000_clip1.mov", b"video-one" * 200)
    (src / "2026-12-28_100000_clip1.txt").write_text("Morning coffee in Kyoto\n", encoding="utf-8")
    _write_dummy_video(src / "nested" / "2026-12-29_clip2.MP4", b"video-two" * 200)
    # Hidden non-icloud file and non-video file should be ignored.
    (src / ".DS_Store").write_bytes(b"junk")
    (src / "readme.md").write_text("ignore me", encoding="utf-8")

    # First run: fetches both videos and sidecar.
    res1 = sync_inbox(dst, manifest, source="icloud-drive", from_dir=src)
    assert res1.fetched == 2
    assert res1.skipped == 0
    assert res1.pending_cloud == 0
    assert res1.errors == []
    assert len(res1.items) == 2
    captions = {item.rel_path: item.caption for item in res1.items}
    assert captions["2026-12-28_100000_clip1.mov"] == "Morning coffee in Kyoto"
    assert captions["nested/2026-12-29_clip2.MP4"] is None

    # Verify files staged atomically with no leftover temp files.
    assert (dst / "2026-12-28_100000_clip1.mov").read_bytes() == vid1.read_bytes()
    assert (dst / "2026-12-28_100000_clip1.txt").read_text(encoding="utf-8") == "Morning coffee in Kyoto\n"
    assert (dst / "nested" / "2026-12-29_clip2.MP4").is_file()
    assert not (dst / ".DS_Store").exists()
    assert not any(p.name.endswith(".tmp") for p in dst.rglob("*"))

    # Verify state file persisted beside manifest.json with source:source_id keys.
    state_path = ingest_state_path_for(manifest)
    assert state_path.is_file()
    state_data = json.loads(state_path.read_text(encoding="utf-8"))
    assert "icloud-drive:2026-12-28_100000_clip1.mov" in state_data["entries"]
    assert "icloud-drive:nested/2026-12-29_clip2.MP4" in state_data["entries"]

    # Second run: idempotent skip.
    res2 = sync_inbox(dst, manifest, source="icloud-drive", from_dir=src)
    assert res2.fetched == 0
    assert res2.skipped == 2
    assert res2.pending_cloud == 0
    assert res2.errors == []

    # Sidecar added/updated after video was already synced should still be staged cleanly.
    (src / "nested" / "2026-12-29_clip2.txt").write_text("Late sunset walk", encoding="utf-8")
    res3 = sync_inbox(dst, manifest, source="icloud-drive", from_dir=src)
    assert res3.fetched == 0
    assert res3.skipped == 2
    assert (dst / "nested" / "2026-12-29_clip2.txt").read_text(encoding="utf-8") == "Late sunset walk"


def test_sync_dry_run_leaves_disk_and_state_untouched(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    manifest = tmp_path / "manifest.json"

    _write_dummy_video(src / "clip.mp4")
    (src / "clip.txt").write_text("Hello world", encoding="utf-8")

    res = sync_inbox(dst, manifest, source="folder", from_dir=src, dry_run=True)
    assert res.fetched == 1
    assert res.skipped == 0
    assert res.items[0].rel_path == "clip.mp4"
    assert res.items[0].caption == "Hello world"

    assert not dst.exists()
    assert not ingest_state_path_for(manifest).exists()


def test_sync_in_place_mode_skips_copy_and_records_state(tmp_path: Path) -> None:
    shared = tmp_path / "inbox"
    manifest = tmp_path / "manifest.json"

    _write_dummy_video(shared / "2026-12-28_clip.mov", b"in-place-bytes")
    (shared / ".IMG_9999.MOV.icloud").write_bytes(b"placeholder")

    res1 = sync_inbox(shared, manifest, source="icloud-drive", from_dir=shared)
    assert res1.fetched == 1
    assert res1.skipped == 0
    assert res1.pending_cloud == 1

    state = IngestState.load(ingest_state_path_for(manifest))
    assert state.get("icloud-drive", "2026-12-28_clip.mov") is not None
    assert state.get("icloud-drive", ".IMG_9999.MOV.icloud") is None

    res2 = sync_inbox(shared, manifest, source="icloud-drive", from_dir=shared)
    assert res2.fetched == 0
    assert res2.skipped == 1
    assert res2.pending_cloud == 1


def test_evicted_icloud_stubs_detected_in_sync_and_check(tmp_path: Path) -> None:
    src = tmp_path / "icloud"
    dst = tmp_path / "inbox"
    manifest = tmp_path / "manifest.json"
    src.mkdir()
    dst.mkdir()

    _write_dummy_video(src / "ready.mp4")
    (src / ".IMG_0001.MOV.icloud").write_bytes(b"evicted")
    (src / ".IMG_0002.mp4.icloud").write_bytes(b"evicted")
    # Non-video .icloud stub should not be counted as a pending video stub.
    (src / ".notes.txt.icloud").write_bytes(b"evicted-text")

    adapter = FolderIngestAdapter(from_dir=src, name="icloud-drive", inbox_dir=dst)
    issues = adapter.check()
    assert len(issues) == 1
    assert "2 evicted .icloud stub file(s)" in issues[0]
    assert adapter.inspect() == (1, 2)

    res = sync_inbox(dst, manifest, source="icloud-drive", from_dir=src)
    assert res.fetched == 1
    assert res.pending_cloud == 2
    assert (dst / "ready.mp4").is_file()
    assert not (dst / ".IMG_0001.MOV.icloud").exists()

    state = IngestState.load(ingest_state_path_for(manifest))
    assert len(state.entries) == 1
    assert state.get("icloud-drive", "ready.mp4") is not None


def test_check_reports_missing_source_and_unwritable_inbox(tmp_path: Path) -> None:
    missing_src = tmp_path / "does_not_exist"
    readonly_inbox = tmp_path / "ro_inbox"
    readonly_inbox.mkdir()
    os.chmod(readonly_inbox, 0o555)
    try:
        adapter = FolderIngestAdapter(
            from_dir=missing_src, name="icloud-drive", inbox_dir=readonly_inbox
        )
        issues = adapter.check()
        assert any("Source directory does not exist" in msg for msg in issues)
        assert any("not writable" in msg for msg in issues)
    finally:
        os.chmod(readonly_inbox, 0o755)


def test_workspace_lock_fails_fast_on_concurrent_contention(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    lock_file = lock_path_for(manifest)

    with workspace_lock(lock_file):
        with pytest.raises(IngestLockError, match="already running"):
            with workspace_lock(lock_file):
                pass

    # Lock is released cleanly after exiting the context.
    with workspace_lock(lock_file):
        assert lock_file.is_file()


def test_sync_config_resolvers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONE_SEC_SYNC_SOURCE", raising=False)
    monkeypatch.delenv("ONE_SEC_SYNC_DIR", raising=False)
    monkeypatch.delenv("ONE_SEC_INBOX_DIR", raising=False)

    assert resolve_sync_source() == DEFAULT_SYNC_SOURCE
    assert resolve_sync_dir("icloud-drive") == DEFAULT_ICLOUD_SYNC_DIR.expanduser()
    assert resolve_inbox_dir() == DEFAULT_INBOX_DIR.expanduser()

    with pytest.raises(ValueError, match="requires --from-dir or ONE_SEC_SYNC_DIR"):
        resolve_sync_dir("folder")

    monkeypatch.setenv("ONE_SEC_SYNC_SOURCE", "folder")
    monkeypatch.setenv("ONE_SEC_SYNC_DIR", "~/custom-sync")
    monkeypatch.setenv("ONE_SEC_INBOX_DIR", "~/custom-inbox")

    assert resolve_sync_source() == "folder"
    assert resolve_sync_dir("folder") == Path("~/custom-sync").expanduser()
    assert resolve_inbox_dir() == Path("~/custom-inbox").expanduser()

    with pytest.raises(ValueError, match="Invalid sync source"):
        resolve_sync_source("unknown-source")
