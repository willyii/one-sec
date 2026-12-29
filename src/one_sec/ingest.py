"""Mobile/folder video ingestion adapters, incremental state, and workspace lock."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from one_sec.config import (
    DEFAULT_SYNC_SOURCE,
    VALID_SYNC_SOURCES,
    resolve_sync_dir,
)
from one_sec.media import SUPPORTED_EXTENSIONS

logger = logging.getLogger(__name__)

INGEST_STATE_FILENAME = ".one-sec-ingest.json"
WORKSPACE_LOCK_FILENAME = ".one-sec.lock"
INGEST_STATE_VERSION = 1
HYDRATE_READ_BYTES = 1024


class IngestError(RuntimeError):
    """Raised when ingestion setup, state persistence, or syncing fails."""


class IngestLockError(IngestError):
    """Raised when another one-sec process already holds the workspace lock."""


@dataclass(frozen=True)
class IngestItem:
    """A single video item synced (or slated for sync) from an upstream source."""

    rel_path: str
    source: str
    source_id: str
    caption: str | None = None


@dataclass
class IngestResult:
    """Summary of an ingestion sync run."""

    fetched: int = 0
    skipped: int = 0
    pending_cloud: int = 0
    items: list[IngestItem] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def ingest_state_path_for(manifest_path: Path) -> Path:
    """Return `.one-sec-ingest.json` path living beside `manifest_path`."""
    return manifest_path.parent / INGEST_STATE_FILENAME


def lock_path_for(manifest_path: Path) -> Path:
    """Return `.one-sec.lock` path living beside `manifest_path`."""
    return manifest_path.parent / WORKSPACE_LOCK_FILENAME


@contextlib.contextmanager
def workspace_lock(lock_path: Path) -> Iterator[None]:
    """Acquire a non-blocking exclusive advisory lock on `lock_path`."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise IngestLockError(
                    f"Another one-sec process is already running (lock held: {lock_path}). "
                    "Wait for it to finish and try again."
                ) from exc
            raise IngestLockError(
                f"Failed to acquire workspace lock {lock_path}: {exc}"
            ) from exc

        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n")
            fh.flush()
        except OSError:
            pass

        try:
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        fh.close()


class IngestState:
    """Incremental ingestion state persisted atomically in `.one-sec-ingest.json`."""

    def __init__(
        self,
        entries: dict[str, dict[str, Any]] | None = None,
        *,
        path: Path | None = None,
    ) -> None:
        self.entries: dict[str, dict[str, Any]] = dict(entries) if entries else {}
        self.path = path

    @staticmethod
    def make_key(source: str, source_id: str) -> str:
        return f"{source}:{source_id}"

    def get(self, source: str, source_id: str) -> dict[str, Any] | None:
        return self.entries.get(self.make_key(source, source_id))

    def is_synced(
        self,
        source: str,
        source_id: str,
        *,
        size: int,
        mtime_ns: int,
    ) -> bool:
        entry = self.get(source, source_id)
        if not entry:
            return False
        return entry.get("size") == size and entry.get("mtime_ns") == mtime_ns

    def record(
        self,
        source: str,
        source_id: str,
        *,
        rel_path: str,
        size: int,
        mtime_ns: int,
        synced_at: str | None = None,
    ) -> None:
        timestamp = synced_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.entries[self.make_key(source, source_id)] = {
            "rel_path": rel_path,
            "size": int(size),
            "mtime_ns": int(mtime_ns),
            "synced_at": timestamp,
        }

    @classmethod
    def load(cls, path: Path) -> IngestState:
        if not path.exists():
            return cls(path=path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IngestError(f"Failed to read ingest state {path}: {exc}") from exc

        if not isinstance(raw, dict):
            raise IngestError(f"Invalid ingest state format in {path}: expected object.")

        version = raw.get("version", INGEST_STATE_VERSION)
        if version != INGEST_STATE_VERSION:
            raise IngestError(
                f"Unsupported ingest state version {version!r} in {path}."
            )

        entries = raw.get("entries", {})
        if not isinstance(entries, dict):
            raise IngestError(f"Invalid 'entries' in ingest state {path}.")

        return cls(entries=entries, path=path)

    def save(self, path: Path | None = None) -> None:
        target = path or self.path
        if target is None:
            raise IngestError("No path specified for saving IngestState.")
        target.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "version": INGEST_STATE_VERSION,
            "entries": dict(sorted(self.entries.items())),
        }
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=".one-sec-ingest-",
                suffix=".tmp",
                delete=False,
            ) as tmp_fh:
                tmp_path = tmp_fh.name
                json.dump(payload, tmp_fh, indent=2, ensure_ascii=False)
                tmp_fh.write("\n")
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except OSError as exc:
            raise IngestError(f"Failed to save ingest state {target}: {exc}") from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)


class IngestAdapter(Protocol):
    """Protocol implemented by all ingestion adapters."""

    name: str

    def check(self) -> list[str]: ...

    def sync(
        self,
        inbox_dir: Path,
        state: IngestState,
        *,
        dry_run: bool = False,
        on_progress: Callable[[str], None] | None = None,
    ) -> IngestResult: ...


def _is_evicted_video_stub(filename: str) -> bool:
    """Return True if `filename` is a macOS iCloud evicted stub for a video file."""
    if not (filename.startswith(".") and filename.endswith(".icloud")):
        return False
    inner = filename[1 : -len(".icloud")]
    if not inner:
        return False
    return Path(inner).suffix.lower() in SUPPORTED_EXTENSIONS


def _read_sidecar_caption(sidecar_path: Path) -> str | None:
    if not sidecar_path.is_file():
        return None
    try:
        text = sidecar_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` atomically via a dot-prefixed temp file in `dst.parent`."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dst.parent,
            prefix=f".{dst.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = tmp_fh.name
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def _sidecar_needs_sync(src_sidecar: Path, dst_sidecar: Path) -> bool:
    if not src_sidecar.is_file():
        return False
    if not dst_sidecar.is_file():
        return True
    src_st = src_sidecar.stat()
    dst_st = dst_sidecar.stat()
    return src_st.st_size != dst_st.st_size or src_st.st_mtime_ns != dst_st.st_mtime_ns


def _check_dir_writable(path: Path) -> str | None:
    """Verify `path` (or its nearest existing parent) is a writable directory."""
    if path.exists():
        if not path.is_dir():
            return f"Local inbox path is not a directory: {path}"
        if not os.access(path, os.W_OK | os.X_OK):
            return f"Local inbox directory is not writable: {path}"
        return None

    for parent in path.parents:
        if parent.exists():
            if not parent.is_dir():
                return f"Parent of local inbox path is not a directory: {parent}"
            if not os.access(parent, os.W_OK | os.X_OK):
                return f"Cannot create local inbox directory {path} (parent not writable: {parent})"
            return None
    return None


class FolderIngestAdapter:
    """Ingestion adapter for local folders and macOS iCloud Drive directories."""

    def __init__(
        self,
        from_dir: Path,
        *,
        name: str = "folder",
        inbox_dir: Path | None = None,
    ) -> None:
        self.name = name
        self.from_dir = Path(from_dir).expanduser()
        self.inbox_dir = Path(inbox_dir).expanduser() if inbox_dir is not None else None

    def _scan_source(self) -> tuple[list[Path], list[Path]]:
        """Walk `from_dir` and return (materialized_videos, evicted_icloud_stubs)."""
        videos: list[Path] = []
        stubs: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.from_dir):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            base = Path(dirpath)
            for filename in sorted(filenames):
                if _is_evicted_video_stub(filename):
                    stubs.append(base / filename)
                    continue
                if filename.startswith("."):
                    continue
                if Path(filename).suffix.lower() in SUPPORTED_EXTENSIONS:
                    videos.append(base / filename)
        return videos, stubs

    def inspect(self) -> tuple[int, int]:
        """Return `(materialized_video_count, pending_icloud_stub_count)`."""
        if not self.from_dir.is_dir():
            return 0, 0
        videos, stubs = self._scan_source()
        return len(videos), len(stubs)

    def check(self) -> list[str]:
        """Run preflight diagnostics and return human-readable issues/warnings."""
        issues: list[str] = []
        if not self.from_dir.exists():
            hint = (
                " Create 'one-sec/inbox' in iCloud Drive or set --from-dir / ONE_SEC_SYNC_DIR."
                if self.name == "icloud-drive"
                else " Verify --from-dir or ONE_SEC_SYNC_DIR."
            )
            issues.append(f"Source directory does not exist: {self.from_dir}.{hint}")
        elif not self.from_dir.is_dir():
            issues.append(f"Source path is not a directory: {self.from_dir}")
        else:
            _, stubs = self._scan_source()
            if stubs:
                issues.append(
                    f"{len(stubs)} evicted .icloud stub file(s) pending download in {self.from_dir}. "
                    "Open Finder or run `brctl download` to materialize them."
                )

        if self.inbox_dir is not None:
            inbox_issue = _check_dir_writable(self.inbox_dir)
            if inbox_issue:
                issues.append(inbox_issue)

        return issues

    def sync(
        self,
        inbox_dir: Path,
        state: IngestState,
        *,
        dry_run: bool = False,
        on_progress: Callable[[str], None] | None = None,
    ) -> IngestResult:
        if not self.from_dir.is_dir():
            raise IngestError(f"Source directory does not exist: {self.from_dir}")

        target_inbox = Path(inbox_dir).expanduser()
        in_place = self.from_dir.resolve() == target_inbox.resolve()
        result = IngestResult()

        videos, stubs = self._scan_source()

        for stub_path in stubs:
            rel_posix = stub_path.relative_to(self.from_dir).as_posix()
            result.pending_cloud += 1
            logger.warning(
                "Skipping evicted iCloud stub (not yet downloaded locally): %s",
                rel_posix,
            )
            if on_progress is not None:
                on_progress(f"[pending-cloud] {rel_posix}")

        for src_path in videos:
            rel_path = src_path.relative_to(self.from_dir)
            rel_posix = rel_path.as_posix()
            source_id = rel_posix
            dst_path = target_inbox / rel_path
            src_sidecar = src_path.with_suffix(".txt")
            dst_sidecar = dst_path.with_suffix(".txt")

            try:
                st = src_path.stat()
                size = st.st_size
                mtime_ns = st.st_mtime_ns
                caption = _read_sidecar_caption(src_sidecar)

                already_synced = state.is_synced(
                    self.name, source_id, size=size, mtime_ns=mtime_ns
                ) and (in_place or dst_path.is_file())

                if already_synced:
                    if not in_place and _sidecar_needs_sync(src_sidecar, dst_sidecar):
                        if not dry_run:
                            _atomic_copy(src_sidecar, dst_sidecar)
                        if on_progress is not None:
                            prefix = "[dry-run] would update sidecar" if dry_run else "[sidecar]"
                            on_progress(f"{prefix} {rel_path.with_suffix('.txt').as_posix()}")
                    result.skipped += 1
                    continue

                if dry_run:
                    result.fetched += 1
                    result.items.append(
                        IngestItem(
                            rel_path=rel_posix,
                            source=self.name,
                            source_id=source_id,
                            caption=caption,
                        )
                    )
                    if on_progress is not None:
                        on_progress(f"[dry-run] would sync {rel_posix}")
                    continue

                # Trigger macOS APFS dataless hydration before staging/stat.
                with open(src_path, "rb") as fh:
                    fh.read(HYDRATE_READ_BYTES)
                st = src_path.stat()
                size = st.st_size
                mtime_ns = st.st_mtime_ns

                if not in_place:
                    _atomic_copy(src_path, dst_path)
                    if src_sidecar.is_file():
                        _atomic_copy(src_sidecar, dst_sidecar)

                state.record(
                    self.name,
                    source_id,
                    rel_path=rel_posix,
                    size=size,
                    mtime_ns=mtime_ns,
                )
                result.fetched += 1
                result.items.append(
                    IngestItem(
                        rel_path=rel_posix,
                        source=self.name,
                        source_id=source_id,
                        caption=caption,
                    )
                )
                if on_progress is not None:
                    on_progress(f"[synced] {rel_posix}")
            except OSError as exc:
                result.errors.append((rel_posix, str(exc)))

        return result


def create_adapter(
    source: str,
    *,
    from_dir: Path,
    inbox_dir: Path | None = None,
) -> IngestAdapter:
    """Instantiate an ingestion adapter for `source`."""
    if source not in VALID_SYNC_SOURCES:
        raise IngestError(
            f"Unsupported sync source {source!r}; expected one of {VALID_SYNC_SOURCES}."
        )
    return FolderIngestAdapter(from_dir=from_dir, name=source, inbox_dir=inbox_dir)


def sync_inbox(
    inbox_dir: Path,
    manifest_path: Path,
    *,
    source: str = DEFAULT_SYNC_SOURCE,
    from_dir: Path | None = None,
    dry_run: bool = False,
    on_progress: Callable[[str], None] | None = None,
    hold_lock: bool = True,
    adapter: IngestAdapter | None = None,
) -> IngestResult:
    """Run an incremental sync into `inbox_dir`, guarded by `.one-sec.lock`."""
    if adapter is None:
        resolved_from = resolve_sync_dir(source, from_dir)
        adapter = create_adapter(source, from_dir=resolved_from, inbox_dir=inbox_dir)

    lock_ctx = (
        workspace_lock(lock_path_for(manifest_path))
        if hold_lock
        else contextlib.nullcontext()
    )
    with lock_ctx:
        state_path = ingest_state_path_for(manifest_path)
        state = IngestState.load(state_path)
        result = adapter.sync(
            inbox_dir,
            state,
            dry_run=dry_run,
            on_progress=on_progress,
        )
        if not dry_run:
            state.save(state_path)
        return result
