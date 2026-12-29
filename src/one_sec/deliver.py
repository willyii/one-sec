"""Monthly (`YYYY-MM.mp4`) and yearly/YTD (`YYYY.mp4`) reel delivery to iCloud Drive."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from one_sec.config import DEFAULT_WORKERS, resolve_font_path
from one_sec.ingest import lock_path_for, workspace_lock
from one_sec.manifest import Manifest, load_manifest
from one_sec.renderer import RENDER_CACHE_VERSION, render_reel

DELIVER_STATE_FILENAME = ".one-sec-deliver.json"
DELIVER_STATE_VERSION = 1


class DeliverError(RuntimeError):
    """Raised when reel delivery setup, state persistence, or execution fails."""


@dataclass(frozen=True)
class PeriodSpec:
    """A monthly (`YYYY-MM`) or yearly/YTD (`YYYY`) reel target."""

    kind: Literal["month", "year"]
    label: str
    date_from: str
    date_to: str
    filename: str
    day_count: int


@dataclass
class DeliverResult:
    """Summary of a `one-sec deliver` run."""

    reels_dir: Path
    delivered: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    months_delivered: int = 0
    years_delivered: int = 0


def deliver_state_path_for(manifest_path: Path) -> Path:
    """Return `.one-sec-deliver.json` path living beside `manifest_path`."""
    return manifest_path.parent / DELIVER_STATE_FILENAME


class DeliverState:
    """Incremental delivery state persisted atomically in `.one-sec-deliver.json`."""

    def __init__(
        self,
        entries: dict[str, dict[str, Any]] | None = None,
        *,
        path: Path | None = None,
    ) -> None:
        self.entries: dict[str, dict[str, Any]] = dict(entries) if entries else {}
        self.path = path

    def get(self, label: str) -> dict[str, Any] | None:
        return self.entries.get(label)

    def matches(self, label: str, fingerprint: str) -> bool:
        entry = self.get(label)
        if not entry:
            return False
        return entry.get("fingerprint") == fingerprint

    def record(
        self,
        period: PeriodSpec,
        fingerprint: str,
        *,
        delivered_at: str | None = None,
    ) -> None:
        timestamp = delivered_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.entries[period.label] = {
            "fingerprint": fingerprint,
            "filename": period.filename,
            "day_count": period.day_count,
            "delivered_at": timestamp,
        }

    @classmethod
    def load(cls, path: Path) -> DeliverState:
        if not path.exists():
            return cls(path=path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeliverError(f"Failed to read deliver state {path}: {exc}") from exc

        if not isinstance(raw, dict):
            raise DeliverError(f"Invalid deliver state format in {path}: expected object.")

        version = raw.get("version", DELIVER_STATE_VERSION)
        if version != DELIVER_STATE_VERSION:
            raise DeliverError(
                f"Unsupported deliver state version {version!r} in {path}."
            )

        entries = raw.get("entries", {})
        if not isinstance(entries, dict):
            raise DeliverError(f"Invalid 'entries' in deliver state {path}.")

        return cls(entries=entries, path=path)

    def save(self, path: Path | None = None) -> None:
        target = path or self.path
        if target is None:
            raise DeliverError("No path specified for saving DeliverState.")
        target.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "version": DELIVER_STATE_VERSION,
            "entries": dict(sorted(self.entries.items())),
        }
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=".one-sec-deliver-",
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
            raise DeliverError(f"Failed to save deliver state {target}: {exc}") from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)


def discover_periods(manifest: Manifest) -> list[PeriodSpec]:
    """Discover sorted monthly (`YYYY-MM`) and yearly (`YYYY`) periods with selected days.

    Returns all sorted monthly periods first, followed by all sorted yearly periods so
    yearly renders achieve 100% `.one-sec-cache/` hits from the monthly passes.
    """
    month_counts: Counter[str] = Counter()
    year_counts: Counter[str] = Counter()

    for date_key, day in manifest.days.items():
        if day.selected is None:
            continue
        month_label = date_key[:7]
        year_label = date_key[:4]
        month_counts[month_label] += 1
        year_counts[year_label] += 1

    months = [
        PeriodSpec(
            kind="month",
            label=label,
            date_from=f"{label}-01",
            date_to=f"{label}-31",
            filename=f"{label}.mp4",
            day_count=month_counts[label],
        )
        for label in sorted(month_counts.keys())
    ]
    years = [
        PeriodSpec(
            kind="year",
            label=label,
            date_from=f"{label}-01-01",
            date_to=f"{label}-12-31",
            filename=f"{label}.mp4",
            day_count=year_counts[label],
        )
        for label in sorted(year_counts.keys())
    ]
    return months + years


def compute_period_fingerprint(
    manifest: Manifest,
    period: PeriodSpec,
    *,
    font_path: str | None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint for a period's selected days and render config."""
    days_payload: list[dict[str, Any]] = []
    for date_key in sorted(manifest.days.keys()):
        if date_key < period.date_from or date_key > period.date_to:
            continue
        day = manifest.days[date_key]
        if day.selected is None:
            continue
        sel = day.selected
        source_sha256 = ""
        for cand in day.candidates:
            if cand.path == sel.path:
                source_sha256 = cand.sha256
                break
        days_payload.append(
            {
                "date": day.date,
                "path": sel.path,
                "source_sha256": source_sha256,
                "start_sec": round(sel.start_sec, 3),
                "duration_sec": round(sel.duration_sec, 3),
                "overlay_position": sel.overlay_position,
                "note": day.note or "",
            }
        )

    payload = {
        "v": RENDER_CACHE_VERSION,
        "font_path": font_path or "",
        "days": days_payload,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def deliver_reels(
    manifest_path: Path,
    reels_dir: Path,
    *,
    font_override: str | None = None,
    cache_dir: Path | None = None,
    workers: int = DEFAULT_WORKERS,
    dry_run: bool = False,
    force: bool = False,
    hold_lock: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> DeliverResult:
    """Render and atomically publish monthly (`YYYY-MM.mp4`) and yearly (`YYYY.mp4`) reels."""
    target_dir = Path(reels_dir).expanduser()
    font_path = resolve_font_path(override=font_override)

    lock_ctx = (
        workspace_lock(lock_path_for(manifest_path))
        if hold_lock
        else contextlib.nullcontext()
    )
    with lock_ctx:
        manifest = load_manifest(manifest_path)
        periods = discover_periods(manifest)
        if not periods:
            raise DeliverError(
                "No selected days found to deliver. Run `one-sec select` or select clips in manifest.json."
            )

        state_path = deliver_state_path_for(manifest_path)
        state = DeliverState.load(state_path)
        result = DeliverResult(reels_dir=target_dir)

        for period in periods:
            fingerprint = compute_period_fingerprint(
                manifest, period, font_path=font_path
            )
            dest_path = target_dir / period.filename
            dest_exists = dest_path.is_file() and dest_path.stat().st_size > 0

            if not force and state.matches(period.label, fingerprint) and dest_exists:
                result.skipped.append(period.label)
                if on_progress is not None:
                    on_progress(f"  [deliver] {period.filename} (unchanged, skipped)")
                continue

            if dry_run:
                result.delivered.append(dest_path)
                if period.kind == "month":
                    result.months_delivered += 1
                else:
                    result.years_delivered += 1
                if on_progress is not None:
                    on_progress(
                        f"  [dry-run] would deliver {dest_path} ({period.day_count} day(s))"
                    )
                continue

            if on_progress is not None:
                on_progress(
                    f"  [deliver] rendering {period.filename} ({period.day_count} day(s))..."
                )
            render_reel(
                manifest_path,
                dest_path,
                date_from=period.date_from,
                date_to=period.date_to,
                font_override=font_path,
                cache_dir=cache_dir,
                workers=workers,
                on_progress=on_progress,
            )
            state.record(period, fingerprint)
            state.save(state_path)

            result.delivered.append(dest_path)
            if period.kind == "month":
                result.months_delivered += 1
            else:
                result.years_delivered += 1
            if on_progress is not None:
                on_progress(f"  [deliver] published {dest_path}")

        return result
