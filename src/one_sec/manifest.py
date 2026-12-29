"""Manifest schema (v1), validation, atomic persistence, and lock protection."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MANIFEST_VERSION = 1

VALID_OVERLAY_POSITIONS: tuple[str, ...] = (
    "bottom_left",
    "bottom_right",
    "top_left",
    "top_right",
)
DEFAULT_OVERLAY_POSITION = "bottom_left"

VALID_SOURCES: tuple[str, ...] = ("ai", "auto", "manual")


class ManifestError(ValueError):
    """Raised when a manifest file is malformed or has an unsupported version."""


@dataclass
class Candidate:
    """Metadata for a single scanned video candidate."""

    path: str
    sha256: str
    duration_sec: float
    width: int
    height: int
    has_audio: bool
    captured_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "duration_sec": self.duration_sec,
            "width": self.width,
            "height": self.height,
            "has_audio": self.has_audio,
            "captured_at": self.captured_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Candidate:
        try:
            return cls(
                path=str(data["path"]),
                sha256=str(data["sha256"]),
                duration_sec=float(data["duration_sec"]),
                width=int(data["width"]),
                height=int(data["height"]),
                has_audio=bool(data["has_audio"]),
                captured_at=str(data["captured_at"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"Invalid candidate entry: {exc}") from exc


@dataclass
class Selection:
    """Selected clip and 1-second window for a day."""

    path: str
    start_sec: float
    duration_sec: float = 1.0
    overlay_position: str = DEFAULT_OVERLAY_POSITION
    source: str = "ai"
    ai_reason: str | None = None

    def __post_init__(self) -> None:
        if self.overlay_position not in VALID_OVERLAY_POSITIONS:
            self.overlay_position = DEFAULT_OVERLAY_POSITION
        if self.source not in VALID_SOURCES:
            raise ManifestError(
                f"Invalid selection source {self.source!r}; expected one of {VALID_SOURCES}."
            )
        if self.start_sec < 0:
            raise ManifestError(f"Selection start_sec must be >= 0, got {self.start_sec}.")
        if self.duration_sec <= 0:
            raise ManifestError(
                f"Selection duration_sec must be > 0, got {self.duration_sec}."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "start_sec": self.start_sec,
            "duration_sec": self.duration_sec,
            "overlay_position": self.overlay_position,
            "source": self.source,
            "ai_reason": self.ai_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Selection:
        try:
            raw_pos = data.get("overlay_position") or DEFAULT_OVERLAY_POSITION
            overlay_position = (
                raw_pos if raw_pos in VALID_OVERLAY_POSITIONS else DEFAULT_OVERLAY_POSITION
            )
            return cls(
                path=str(data["path"]),
                start_sec=float(data["start_sec"]),
                duration_sec=float(data.get("duration_sec", 1.0)),
                overlay_position=overlay_position,
                source=str(data.get("source", "ai")),
                ai_reason=data.get("ai_reason"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"Invalid selection entry: {exc}") from exc


@dataclass
class DayEntry:
    """All candidates and selection state for a single calendar date."""

    date: str
    candidates: list[Candidate] = field(default_factory=list)
    selected: Selection | None = None
    note: str | None = None
    locked: bool = False

    def is_protected(self, *, force: bool = False) -> bool:
        """Return True if this day must not be overwritten by `one-sec select`.

        - `locked: true` always protects a day, even when `--force` is passed.
        - Without `--force`, any existing selection (including `source: "manual"`)
          protects the day from being overwritten.
        """
        if self.locked:
            return True
        if self.selected is None:
            return False
        return not force

    def can_select(self, *, force: bool = False) -> bool:
        """Return True if this day is eligible for AI selection."""
        return bool(self.candidates) and not self.is_protected(force=force)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "candidates": [c.to_dict() for c in self.candidates],
            "selected": self.selected.to_dict() if self.selected is not None else None,
            "note": self.note,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, date_key: str, data: dict[str, Any]) -> DayEntry:
        try:
            date_val = str(data.get("date", date_key))
            candidates = [Candidate.from_dict(c) for c in data.get("candidates", [])]
            raw_selected = data.get("selected")
            selected = Selection.from_dict(raw_selected) if raw_selected is not None else None
            note = data.get("note")
            if note is not None:
                note = str(note)
            locked = bool(data.get("locked", False))
            return cls(
                date=date_val,
                candidates=candidates,
                selected=selected,
                note=note,
                locked=locked,
            )
        except (TypeError, ValueError) as exc:
            raise ManifestError(f"Invalid day entry for {date_key!r}: {exc}") from exc


@dataclass
class Manifest:
    """Root v1 manifest document."""

    version: int = MANIFEST_VERSION
    inbox_dir: str = ""
    days: dict[str, DayEntry] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.version != MANIFEST_VERSION:
            raise ManifestError(
                f"Unsupported manifest version {self.version}; expected {MANIFEST_VERSION}."
            )

    def known_hashes(self) -> set[str]:
        """Return all candidate SHA-256 hashes already tracked in the manifest."""
        return {
            candidate.sha256
            for day in self.days.values()
            for candidate in day.candidates
        }

    def to_dict(self) -> dict[str, Any]:
        sorted_days = {
            date_key: self.days[date_key].to_dict()
            for date_key in sorted(self.days.keys())
        }
        return {
            "version": self.version,
            "inbox_dir": self.inbox_dir,
            "days": sorted_days,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Manifest:
        if not isinstance(data, dict):
            raise ManifestError("Manifest root must be a JSON object.")
        version = data.get("version")
        if version != MANIFEST_VERSION:
            raise ManifestError(
                f"Unsupported manifest version {version!r}; expected {MANIFEST_VERSION}."
            )
        inbox_dir = str(data.get("inbox_dir", ""))
        raw_days = data.get("days", {})
        if not isinstance(raw_days, dict):
            raise ManifestError("Manifest 'days' field must be an object.")
        days = {
            str(date_key): DayEntry.from_dict(str(date_key), day_data)
            for date_key, day_data in sorted(raw_days.items())
        }
        return cls(version=MANIFEST_VERSION, inbox_dir=inbox_dir, days=days)


def resolve_inbox_dir(manifest: Manifest, manifest_path: Path) -> Path:
    """Resolve `manifest.inbox_dir` into a usable filesystem path."""
    raw = Path(manifest.inbox_dir).expanduser()
    if raw.is_absolute():
        return raw
    # Prefer path relative to current working directory if it exists,
    # otherwise fall back to relative to the manifest's parent directory.
    if raw.exists():
        return raw.resolve()
    manifest_relative = (manifest_path.parent / raw).resolve()
    if manifest_relative.exists():
        return manifest_relative
    return manifest_relative


def load_manifest(path: Path) -> Manifest:
    """Load and validate a manifest JSON file from disk."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ManifestError(f"Failed to read manifest {path}: {exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"Malformed JSON in manifest {path}: {exc}") from exc

    return Manifest.from_dict(data)


def save_manifest(manifest: Manifest, path: Path) -> None:
    """Atomically write the manifest JSON file to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
