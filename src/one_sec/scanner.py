"""Recursive video discovery, SHA-256 deduplication, and non-destructive manifest merge."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from one_sec.config import DEFAULT_WORKERS
from one_sec.manifest import (
    Candidate,
    DayEntry,
    Manifest,
    load_manifest,
    save_manifest,
)
from one_sec.media import SUPPORTED_EXTENSIONS, MediaError, extract_capture_date, probe_video

logger = logging.getLogger(__name__)

_HASH_CHUNK_SIZE = 1024 * 1024  # 1 MiB
MAX_NOTE_LENGTH = 60


@dataclass
class ScanResult:
    """Summary of a `one-sec scan` run."""

    scanned: int = 0
    added: int = 0
    skipped_duplicates: int = 0
    days_total: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)


def compute_sha256(path: Path) -> str:
    """Compute hex SHA-256 digest of a file using streaming reads."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.hexdigest()


def discover_videos(inbox_dir: Path) -> list[Path]:
    """Recursively find supported video files under `inbox_dir`, sorted deterministically."""
    if not inbox_dir.is_dir():
        raise FileNotFoundError(f"Inbox directory does not exist: {inbox_dir}")

    found: list[Path] = []
    for path in inbox_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(inbox_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if path.suffix.lower() in SUPPORTED_EXTENSIONS:
            found.append(path)

    found.sort(key=lambda p: p.relative_to(inbox_dir).as_posix())
    return found


def _read_sidecar_caption(video_path: Path) -> str | None:
    """Read and normalize optional sibling `<video_stem>.txt` caption (<= 60 chars)."""
    sidecar_path = video_path.with_suffix(".txt")
    if not sidecar_path.is_file():
        return None
    try:
        raw = sidecar_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Ignoring unreadable sidecar caption %s: %s", sidecar_path, exc)
        return None
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    return cleaned[:MAX_NOTE_LENGTH]


def _maybe_apply_sidecar_caption(day_entry: DayEntry, video_path: Path) -> None:
    """Populate `day_entry.note` from `<stem>.txt` only if unlocked and currently empty."""
    if day_entry.locked or (day_entry.note and day_entry.note.strip()):
        return
    caption = _read_sidecar_caption(video_path)
    if caption is not None:
        day_entry.note = caption


def _inspect_video(
    video_path: Path,
    inbox_dir: Path,
    known_hashes: frozenset[str],
) -> tuple[str, str, Candidate | None, str | None, str | None]:
    """Hash and probe a single video. Returns (rel_path, status, candidate, day_date, error)."""
    rel_path = video_path.relative_to(inbox_dir).as_posix()
    try:
        digest = compute_sha256(video_path)
    except OSError as exc:
        return rel_path, "error", None, None, str(exc)

    if digest in known_hashes:
        return rel_path, "duplicate", None, None, None

    try:
        meta = probe_video(video_path)
        day_date, captured_at = extract_capture_date(
            video_path,
            meta.creation_time,
            root_dir=inbox_dir,
        )
    except (MediaError, OSError) as exc:
        return rel_path, "error", None, None, str(exc)

    candidate = Candidate(
        path=rel_path,
        sha256=digest,
        duration_sec=meta.duration_sec,
        width=meta.width,
        height=meta.height,
        has_audio=meta.has_audio,
        captured_at=captured_at,
    )
    return rel_path, "ok", candidate, day_date, None


def scan_inbox(
    inbox_dir: Path,
    manifest_path: Path,
    *,
    workers: int = DEFAULT_WORKERS,
    on_progress: Callable[[str], None] | None = None,
) -> ScanResult:
    """Scan `inbox_dir` and non-destructively merge new candidates into `manifest_path`."""
    if not inbox_dir.is_dir():
        raise FileNotFoundError(f"Inbox directory does not exist: {inbox_dir}")

    if manifest_path.exists():
        manifest = load_manifest(manifest_path)
    else:
        manifest = Manifest(inbox_dir=str(inbox_dir))

    manifest.inbox_dir = str(inbox_dir)
    known_hashes = manifest.known_hashes()
    frozen_known = frozenset(known_hashes)

    result = ScanResult()
    videos = discover_videos(inbox_dir)
    total = len(videos)
    if total == 0:
        result.days_total = len(manifest.days)
        save_manifest(manifest, manifest_path)
        return result

    effective_workers = max(1, min(workers, total))
    inspected: dict[int, tuple[str, str, Candidate | None, str | None, str | None]] = {}

    if effective_workers == 1:
        for idx, video_path in enumerate(videos):
            item = _inspect_video(video_path, inbox_dir, frozen_known)
            inspected[idx] = item
            if on_progress:
                rel_path, status, _, day_date, _ = item
                detail = day_date if status == "ok" else status
                on_progress(f"  [scan {idx + 1}/{total}] {rel_path} ({detail})")
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=effective_workers) as pool:
            future_to_idx = {
                pool.submit(_inspect_video, video_path, inbox_dir, frozen_known): idx
                for idx, video_path in enumerate(videos)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                item = future.result()
                inspected[idx] = item
                completed += 1
                if on_progress:
                    rel_path, status, _, day_date, _ = item
                    detail = day_date if status == "ok" else status
                    on_progress(f"  [scan {completed}/{total}] {rel_path} ({detail})")

    # Build rel_path -> DayEntry lookup so delayed sidecars on existing clips are also picked up.
    path_to_day: dict[str, DayEntry] = {}
    for existing_day in manifest.days.values():
        for existing_cand in existing_day.candidates:
            path_to_day[existing_cand.path] = existing_day

    # Merge in deterministic sorted order and deduplicate within this scan batch.
    for idx in range(total):
        rel_path, status, candidate, day_date, err = inspected[idx]
        result.scanned += 1
        if status == "error":
            logger.warning("Skipping unreadable media %s: %s", rel_path, err)
            result.errors.append((rel_path, err or "Unknown error"))
            continue
        if status == "duplicate" or candidate is None or day_date is None:
            existing_day = path_to_day.get(rel_path)
            if existing_day is not None:
                _maybe_apply_sidecar_caption(existing_day, videos[idx])
            result.skipped_duplicates += 1
            continue
        if candidate.sha256 in known_hashes:
            result.skipped_duplicates += 1
            continue

        day_entry = manifest.days.get(day_date)
        if day_entry is None:
            day_entry = DayEntry(date=day_date)
            manifest.days[day_date] = day_entry

        day_entry.candidates.append(candidate)
        _maybe_apply_sidecar_caption(day_entry, videos[idx])
        path_to_day[rel_path] = day_entry
        known_hashes.add(candidate.sha256)
        result.added += 1

    result.days_total = len(manifest.days)
    save_manifest(manifest, manifest_path)
    return result
