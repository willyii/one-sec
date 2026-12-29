"""Recursive video discovery, SHA-256 deduplication, and non-destructive manifest merge."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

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


def scan_inbox(inbox_dir: Path, manifest_path: Path) -> ScanResult:
    """Scan `inbox_dir` and non-destructively merge new candidates into `manifest_path`."""
    if not inbox_dir.is_dir():
        raise FileNotFoundError(f"Inbox directory does not exist: {inbox_dir}")

    if manifest_path.exists():
        manifest = load_manifest(manifest_path)
    else:
        manifest = Manifest(inbox_dir=str(inbox_dir))

    manifest.inbox_dir = str(inbox_dir)
    known_hashes = manifest.known_hashes()

    result = ScanResult()
    videos = discover_videos(inbox_dir)

    for video_path in videos:
        result.scanned += 1
        rel_path = video_path.relative_to(inbox_dir).as_posix()

        try:
            digest = compute_sha256(video_path)
        except OSError as exc:
            logger.warning("Failed to hash %s: %s", rel_path, exc)
            result.errors.append((rel_path, str(exc)))
            continue

        if digest in known_hashes:
            result.skipped_duplicates += 1
            continue

        try:
            meta = probe_video(video_path)
            day_date, captured_at = extract_capture_date(
                video_path,
                meta.creation_time,
                root_dir=inbox_dir,
            )
        except (MediaError, OSError) as exc:
            logger.warning("Skipping unreadable media %s: %s", rel_path, exc)
            result.errors.append((rel_path, str(exc)))
            continue

        candidate = Candidate(
            path=rel_path,
            sha256=digest,
            duration_sec=meta.duration_sec,
            width=meta.width,
            height=meta.height,
            has_audio=meta.has_audio,
            captured_at=captured_at,
        )

        day_entry = manifest.days.get(day_date)
        if day_entry is None:
            day_entry = DayEntry(date=day_date)
            manifest.days[day_date] = day_entry

        day_entry.candidates.append(candidate)
        known_hashes.add(digest)
        result.added += 1

    result.days_total = len(manifest.days)
    save_manifest(manifest, manifest_path)
    return result
