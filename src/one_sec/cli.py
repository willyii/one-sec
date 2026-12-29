"""Command-line interface for one-sec (`sync`, `scan`, `select`, `render`, `deliver`, `build`)."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv

from one_sec.config import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_OUTPUT_PATH,
    DEFAULT_SELECT_MODE,
    DEFAULT_WORKERS,
    VALID_SELECT_MODES,
    VALID_SYNC_SOURCES,
    load_config,
    resolve_inbox_dir,
    resolve_reels_dir,
    resolve_sync_dir,
    resolve_sync_source,
)
from one_sec.deliver import DeliverError, deliver_reels
from one_sec.ingest import (
    FolderIngestAdapter,
    IngestError,
    create_adapter,
    lock_path_for,
    sync_inbox,
    workspace_lock,
)
from one_sec.manifest import ManifestError
from one_sec.renderer import RenderError, render_reel
from one_sec.scanner import scan_inbox
from one_sec.selector import SelectorError, select_days


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="one-sec",
        description="Local-first, manifest-driven 1-second-everyday video journal CLI.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # one-sec sync
    p_sync = subparsers.add_parser(
        "sync",
        help="Sync new video clips (and sidecar captions) from iCloud Drive or a folder into inbox.",
    )
    p_sync.add_argument(
        "--source",
        choices=VALID_SYNC_SOURCES,
        default=None,
        help="Ingestion adapter name (default: ONE_SEC_SYNC_SOURCE or icloud-drive).",
    )
    p_sync.add_argument(
        "--from-dir",
        type=Path,
        default=None,
        help="Override upstream source directory (overrides ONE_SEC_SYNC_DIR).",
    )
    p_sync.add_argument(
        "--inbox",
        type=Path,
        default=None,
        help="Local staging inbox directory (default: ONE_SEC_INBOX_DIR or media/inbox).",
    )
    p_sync.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be synced without copying files or updating state.",
    )
    p_sync.add_argument(
        "--check",
        action="store_true",
        help="Run preflight diagnostics on source directory, iCloud stubs, and local inbox.",
    )

    # one-sec scan
    p_scan = subparsers.add_parser(
        "scan",
        help="Recursively scan an inbox directory and merge candidates into manifest.json.",
    )
    p_scan.add_argument("inbox_dir", type=Path, help="Directory containing raw video clips.")
    p_scan.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_scan.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Max parallel workers for hashing/probing (default: {DEFAULT_WORKERS}).",
    )

    # one-sec select
    p_select = subparsers.add_parser(
        "select",
        help="Use Gemini to pick the best clip and highlight window for each unselected day.",
    )
    p_select.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_select.add_argument(
        "--date",
        dest="date_filter",
        default=None,
        help="Select only a specific date (YYYY-MM-DD).",
    )
    p_select.add_argument(
        "--ai-note",
        action="store_true",
        help="Ask Gemini to generate a concise caption (<= 60 chars) for each selected day.",
    )
    p_select.add_argument(
        "--force",
        action="store_true",
        help="Re-select unlocked days that already have a selection (never overwrites locked: true).",
    )
    p_select.add_argument(
        "--model",
        default=None,
        help="Override Gemini model name (default: ONE_SEC_MODEL or gemini-2.5-flash).",
    )
    p_select.add_argument(
        "--mode",
        choices=VALID_SELECT_MODES,
        default=DEFAULT_SELECT_MODE,
        help=(
            "Selection strategy: 'auto' (short-clip fast path + contact sheets), "
            "'contact-sheet' (inline JPEG grids), or 'video' (full raw video upload). "
            f"(default: {DEFAULT_SELECT_MODE})."
        ),
    )
    p_select.add_argument(
        "--short-threshold",
        type=float,
        default=None,
        help=(
            "Max duration in seconds for the zero-token short-clip fast path "
            "(default: ONE_SEC_SHORT_THRESHOLD_SEC or max(2.0, target_upper + 1.0))."
        ),
    )
    p_select.add_argument(
        "--clip-duration",
        type=float,
        default=None,
        help=(
            "Fixed target clip duration in seconds, 0.5-5.0 "
            "(default: ONE_SEC_CLIP_DURATION or 1.0)."
        ),
    )
    p_select.add_argument(
        "--adaptive",
        action="store_true",
        help=(
            "Enable AI-adaptive per-day clip duration within [--min-duration, --max-duration] "
            "snapped to 0.5s increments."
        ),
    )
    p_select.add_argument(
        "--min-duration",
        type=float,
        default=None,
        help=(
            "Lower duration bound in seconds for --adaptive mode, 0.5-5.0 "
            "(default: ONE_SEC_MIN_DURATION or 1.5)."
        ),
    )
    p_select.add_argument(
        "--max-duration",
        type=float,
        default=None,
        help=(
            "Upper duration bound in seconds for --adaptive mode, 0.5-5.0 "
            "(default: ONE_SEC_MAX_DURATION or 3.0)."
        ),
    )
    p_select.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Max parallel workers across days (default: {DEFAULT_WORKERS}).",
    )

    # one-sec render
    p_render = subparsers.add_parser(
        "render",
        help="Render selected days into a 1920x1080 30fps compilation MP4.",
    )
    p_render.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_render.add_argument(
        "--from",
        dest="date_from",
        default=None,
        help="Inclusive start date filter (YYYY-MM-DD).",
    )
    p_render.add_argument(
        "--to",
        dest="date_to",
        default=None,
        help="Inclusive end date filter (YYYY-MM-DD).",
    )
    p_render.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output MP4 path (default: {DEFAULT_OUTPUT_PATH}).",
    )
    p_render.add_argument(
        "--font",
        default=None,
        help="Path to font file for date/note overlays (overrides ONE_SEC_FONT).",
    )
    p_render.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory for cached normalized per-day segments (default: .one-sec-cache).",
    )
    p_render.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Max parallel FFmpeg workers across days (default: {DEFAULT_WORKERS}).",
    )

    # one-sec deliver
    p_deliver = subparsers.add_parser(
        "deliver",
        help="Render and atomically deliver monthly (YYYY-MM.mp4) and yearly (YYYY.mp4) reels.",
    )
    p_deliver.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_deliver.add_argument(
        "--reels-dir",
        type=Path,
        default=None,
        help=(
            "Destination directory for delivered reels "
            "(default: ONE_SEC_REELS_DIR or ~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels)."
        ),
    )
    p_deliver.add_argument(
        "--font",
        default=None,
        help="Path to font file for date/note overlays (overrides ONE_SEC_FONT).",
    )
    p_deliver.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory for cached normalized per-day segments (default: .one-sec-cache).",
    )
    p_deliver.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Max parallel FFmpeg workers across days (default: {DEFAULT_WORKERS}).",
    )
    p_deliver.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview which monthly and yearly reels would be built or skipped without writing files.",
    )
    p_deliver.add_argument(
        "--force",
        action="store_true",
        help="Rebuild and re-deliver all periods even if fingerprints match.",
    )

    # one-sec build
    p_build = subparsers.add_parser(
        "build",
        help="Run [sync ->] scan -> select -> render (or --deliver) in sequence.",
    )
    p_build.add_argument(
        "inbox_dir",
        nargs="?",
        type=Path,
        default=None,
        help="Directory containing raw video clips (default: ONE_SEC_INBOX_DIR or media/inbox).",
    )
    p_build.add_argument(
        "--sync",
        action="store_true",
        help="Sync upstream clips into inbox_dir before scanning.",
    )
    p_build.add_argument(
        "--deliver",
        action="store_true",
        help="Deliver monthly (YYYY-MM.mp4) and yearly/YTD (YYYY.mp4) reels to reels_dir instead of --out.",
    )
    p_build.add_argument(
        "--reels-dir",
        type=Path,
        default=None,
        help=(
            "Destination directory when --deliver is enabled "
            "(default: ONE_SEC_REELS_DIR or ~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels)."
        ),
    )
    p_build.add_argument(
        "--source",
        choices=VALID_SYNC_SOURCES,
        default=None,
        help="Ingestion adapter name when --sync is enabled (default: ONE_SEC_SYNC_SOURCE or icloud-drive).",
    )
    p_build.add_argument(
        "--from-dir",
        type=Path,
        default=None,
        help="Override upstream source directory when --sync is enabled (overrides ONE_SEC_SYNC_DIR).",
    )
    p_build.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Path to manifest.json (default: {DEFAULT_MANIFEST_PATH}).",
    )
    p_build.add_argument(
        "--ai-note",
        action="store_true",
        help="Ask Gemini to generate a concise caption (<= 60 chars) for each selected day.",
    )
    p_build.add_argument(
        "--force",
        action="store_true",
        help="Re-select unlocked days that already have a selection.",
    )
    p_build.add_argument(
        "--from",
        dest="date_from",
        default=None,
        help="Inclusive start date filter for rendering (YYYY-MM-DD).",
    )
    p_build.add_argument(
        "--to",
        dest="date_to",
        default=None,
        help="Inclusive end date filter for rendering (YYYY-MM-DD).",
    )
    p_build.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output MP4 path (default: {DEFAULT_OUTPUT_PATH}).",
    )
    p_build.add_argument(
        "--font",
        default=None,
        help="Path to font file for date/note overlays (overrides ONE_SEC_FONT).",
    )
    p_build.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory for cached normalized per-day segments (default: .one-sec-cache).",
    )
    p_build.add_argument(
        "--model",
        default=None,
        help="Override Gemini model name (default: ONE_SEC_MODEL or gemini-2.5-flash).",
    )
    p_build.add_argument(
        "--mode",
        choices=VALID_SELECT_MODES,
        default=DEFAULT_SELECT_MODE,
        help=(
            "Selection strategy: 'auto' (short-clip fast path + contact sheets), "
            "'contact-sheet' (inline JPEG grids), or 'video' (full raw video upload). "
            f"(default: {DEFAULT_SELECT_MODE})."
        ),
    )
    p_build.add_argument(
        "--short-threshold",
        type=float,
        default=None,
        help=(
            "Max duration in seconds for the zero-token short-clip fast path "
            "(default: ONE_SEC_SHORT_THRESHOLD_SEC or max(2.0, target_upper + 1.0))."
        ),
    )
    p_build.add_argument(
        "--clip-duration",
        type=float,
        default=None,
        help=(
            "Fixed target clip duration in seconds, 0.5-5.0 "
            "(default: ONE_SEC_CLIP_DURATION or 1.0)."
        ),
    )
    p_build.add_argument(
        "--adaptive",
        action="store_true",
        help=(
            "Enable AI-adaptive per-day clip duration within [--min-duration, --max-duration] "
            "snapped to 0.5s increments."
        ),
    )
    p_build.add_argument(
        "--min-duration",
        type=float,
        default=None,
        help=(
            "Lower duration bound in seconds for --adaptive mode, 0.5-5.0 "
            "(default: ONE_SEC_MIN_DURATION or 1.5)."
        ),
    )
    p_build.add_argument(
        "--max-duration",
        type=float,
        default=None,
        help=(
            "Upper duration bound in seconds for --adaptive mode, 0.5-5.0 "
            "(default: ONE_SEC_MAX_DURATION or 3.0)."
        ),
    )
    p_build.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Max parallel workers across scan/select/render (default: {DEFAULT_WORKERS}).",
    )

    return parser


_PRINT_LOCK = threading.Lock()


def _print_progress(message: str) -> None:
    with _PRINT_LOCK:
        print(message, flush=True)


def _cmd_sync(args: argparse.Namespace) -> int:
    load_dotenv(override=False)
    source = resolve_sync_source(args.source)
    from_dir = resolve_sync_dir(source, args.from_dir)
    inbox_dir = resolve_inbox_dir(args.inbox)

    if args.check:
        adapter = create_adapter(source, from_dir=from_dir, inbox_dir=inbox_dir)
        issues = adapter.check()
        if isinstance(adapter, FolderIngestAdapter) and from_dir.is_dir():
            materialized, pending_cloud = adapter.inspect()
            print(
                f"[check] source={source} from={from_dir} inbox={inbox_dir} "
                f"({materialized} video(s), {pending_cloud} pending .icloud stub(s)).",
                flush=True,
            )
        else:
            print(
                f"[check] source={source} from={from_dir} inbox={inbox_dir}.",
                flush=True,
            )
        for issue in issues:
            print(f"  [issue] {issue}", file=sys.stderr)
        if not issues:
            print("Sync preflight check passed.", flush=True)
            return 0
        return 1

    result = sync_inbox(
        inbox_dir,
        args.manifest,
        source=source,
        from_dir=from_dir,
        dry_run=args.dry_run,
        on_progress=_print_progress,
        hold_lock=True,
    )
    prefix = "[dry-run] " if args.dry_run else ""
    print(
        f"{prefix}Sync complete ({source}): {result.fetched} fetched, "
        f"{result.skipped} skipped, {result.pending_cloud} pending cloud, "
        f"{len(result.errors)} error(s).",
        flush=True,
    )
    for rel_path, err in result.errors:
        print(f"  [error] {rel_path}: {err}", file=sys.stderr)
    return 1 if result.errors else 0


def _cmd_scan(args: argparse.Namespace) -> int:
    result = scan_inbox(
        args.inbox_dir,
        args.manifest,
        workers=args.workers,
        on_progress=_print_progress,
    )
    print(
        f"Scanned {result.scanned} file(s): "
        f"{result.added} added, {result.skipped_duplicates} duplicate(s) skipped, "
        f"{result.days_total} day(s) in {args.manifest}.",
        flush=True,
    )
    for rel_path, err in result.errors:
        print(f"  [error] {rel_path}: {err}", file=sys.stderr)
    return 0


def _cmd_select(args: argparse.Namespace) -> int:
    cfg = load_config(
        model_override=args.model,
        short_threshold_override=args.short_threshold,
        adaptive=args.adaptive,
        clip_duration_override=args.clip_duration,
        min_duration_override=args.min_duration,
        max_duration_override=args.max_duration,
    )
    result = select_days(
        args.manifest,
        date_filter=args.date_filter,
        ai_note=args.ai_note,
        force=args.force,
        model=cfg.model,
        api_key=cfg.gemini_api_key,
        mode=args.mode,
        short_threshold=cfg.short_threshold_sec,
        duration_policy=cfg.duration_policy,
        workers=args.workers,
        on_progress=_print_progress,
    )
    print(
        f"Selection complete: {result.selected} selected, {result.skipped} skipped, "
        f"{len(result.errors)} error(s)."
    )
    for date_key, err in result.errors:
        print(f"  [error] {date_key}: {err}", file=sys.stderr)
    return 1 if result.errors else 0


def _cmd_render(args: argparse.Namespace) -> int:
    cfg = load_config(
        font_override=args.font,
        cache_dir_override=args.cache_dir,
    )
    result = render_reel(
        args.manifest,
        args.out,
        date_from=args.date_from,
        date_to=args.date_to,
        font_override=cfg.font_path,
        cache_dir=cfg.cache_dir,
        workers=args.workers,
        on_progress=_print_progress,
    )
    print(
        f"Rendered {result.days_rendered} day(s) to {result.output_path} "
        f"(cache: {result.cache_hits} hit(s), {result.cache_misses} rendered)."
    )
    return 0


def _cmd_deliver(args: argparse.Namespace) -> int:
    cfg = load_config(
        font_override=args.font,
        cache_dir_override=args.cache_dir,
    )
    reels_dir = resolve_reels_dir(args.reels_dir)
    result = deliver_reels(
        args.manifest,
        reels_dir,
        font_override=cfg.font_path,
        cache_dir=cfg.cache_dir,
        workers=args.workers,
        dry_run=args.dry_run,
        force=args.force,
        hold_lock=True,
        on_progress=_print_progress,
    )
    prefix = "[dry-run] " if args.dry_run else ""
    print(
        f"{prefix}Delivery complete: {len(result.delivered)} delivered "
        f"({result.months_delivered} month(s), {result.years_delivered} year(s)), "
        f"{len(result.skipped)} skipped -> {result.reels_dir}."
    )
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    cfg = load_config(
        model_override=args.model,
        font_override=args.font,
        cache_dir_override=args.cache_dir,
        short_threshold_override=args.short_threshold,
        adaptive=args.adaptive,
        clip_duration_override=args.clip_duration,
        min_duration_override=args.min_duration,
        max_duration_override=args.max_duration,
    )
    inbox_dir = resolve_inbox_dir(args.inbox_dir)
    with workspace_lock(lock_path_for(args.manifest)):
        sync_errors: list[tuple[str, str]] = []
        if args.sync:
            source = resolve_sync_source(args.source)
            from_dir = resolve_sync_dir(source, args.from_dir)
            sync_res = sync_inbox(
                inbox_dir,
                args.manifest,
                source=source,
                from_dir=from_dir,
                on_progress=_print_progress,
                hold_lock=False,
            )
            print(
                f"[sync] ({source}) {sync_res.fetched} fetched, {sync_res.skipped} skipped, "
                f"{sync_res.pending_cloud} pending cloud, {len(sync_res.errors)} error(s).",
                flush=True,
            )
            for rel_path, err in sync_res.errors:
                print(f"  [sync error] {rel_path}: {err}", file=sys.stderr)
            sync_errors = sync_res.errors

        scan_res = scan_inbox(
            inbox_dir,
            args.manifest,
            workers=args.workers,
            on_progress=_print_progress,
        )
        print(
            f"[scan] {scan_res.scanned} file(s): {scan_res.added} added, "
            f"{scan_res.skipped_duplicates} duplicate(s) skipped, {scan_res.days_total} day(s).",
            flush=True,
        )
        for rel_path, err in scan_res.errors:
            print(f"  [scan error] {rel_path}: {err}", file=sys.stderr)

        sel_res = select_days(
            args.manifest,
            ai_note=args.ai_note,
            force=args.force,
            model=cfg.model,
            api_key=cfg.gemini_api_key,
            mode=args.mode,
            short_threshold=cfg.short_threshold_sec,
            duration_policy=cfg.duration_policy,
            workers=args.workers,
            on_progress=_print_progress,
        )
        print(
            f"[select] {sel_res.selected} selected, {sel_res.skipped} skipped, "
            f"{len(sel_res.errors)} error(s).",
            flush=True,
        )
        for date_key, err in sel_res.errors:
            print(f"  [select error] {date_key}: {err}", file=sys.stderr)

        if args.deliver:
            reels_dir = resolve_reels_dir(args.reels_dir)
            deliver_res = deliver_reels(
                args.manifest,
                reels_dir,
                font_override=cfg.font_path,
                cache_dir=cfg.cache_dir,
                workers=args.workers,
                hold_lock=False,
                on_progress=_print_progress,
            )
            print(
                f"[deliver] {len(deliver_res.delivered)} delivered "
                f"({deliver_res.months_delivered} month(s), {deliver_res.years_delivered} year(s)), "
                f"{len(deliver_res.skipped)} skipped -> {deliver_res.reels_dir}."
            )
        else:
            render_res = render_reel(
                args.manifest,
                args.out,
                date_from=args.date_from,
                date_to=args.date_to,
                font_override=cfg.font_path,
                cache_dir=cfg.cache_dir,
                workers=args.workers,
                on_progress=_print_progress,
            )
            print(
                f"[render] {render_res.days_rendered} day(s) -> {render_res.output_path} "
                f"(cache: {render_res.cache_hits} hit(s), {render_res.cache_misses} rendered)."
            )
        return 1 if (sel_res.errors or sync_errors) else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    try:
        if args.command == "sync":
            return _cmd_sync(args)
        if args.command == "scan":
            return _cmd_scan(args)
        if args.command == "select":
            return _cmd_select(args)
        if args.command == "render":
            return _cmd_render(args)
        if args.command == "deliver":
            return _cmd_deliver(args)
        if args.command == "build":
            return _cmd_build(args)
        parser.error(f"Unknown command: {args.command}")
    except (
        FileNotFoundError,
        ValueError,
        IngestError,
        ManifestError,
        SelectorError,
        RenderError,
        DeliverError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
