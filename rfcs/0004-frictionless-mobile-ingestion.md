# RFC-0004: Frictionless Mobile Video Ingestion (iCloud Drive Backbone & Pluggable Adapters)

- **Status**: Implemented
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md)
- **Supersedes / Superseded by**: None

## 1. Summary

Daily videos are captured on a phone, so manually AirDropping or copying files to a laptop creates habit friction. This RFC introduces a zero-dependency **iCloud Drive backbone** (`iCloud Drive/one-sec/inbox/`) paired with a 1-tap iOS Shortcut, a minimal pluggable **`IngestAdapter`** interface (`one-sec sync` / `one-sec build --sync`), universal `<stem>.txt` caption sidecar support, and a safe `launchd` (`StartCalendarInterval`) local automation workflow — while establishing the symmetric `iCloud Drive/one-sec/reels/` boundary that [RFC-0005](./0005-mobile-reel-access-and-delivery.md) will use for frictionless mobile playback.

## 2. Problem & Goals

- **Eliminate manual file transfer**: Let newly captured iPhone clips flow into `one-sec` via 1 tap on mobile and an idempotent `one-sec sync` (or scheduled `launchd` run) on macOS with zero extra Python dependencies or TCC/Full Disk Access hurdles.
- **Preserve timestamps and mobile captions**: Prevent iOS export metadata loss (`YYYY-MM-DD` filename stamping + `ffprobe` `com.apple.quicktime.creationdate`) and ingest optional per-clip captions via `<video_stem>.txt` sidecars without ever overwriting manually edited notes or conflicting with `--ai-note`.
- **Stay incremental, safe, and extensible**: Avoid re-processing already-ingested clips, handle macOS iCloud dataless/evicted `.icloud` placeholders safely, guard concurrent runs with a lockfile, and define a clean `IngestAdapter` protocol so future optional adapters (e.g., `apple-photos` via `osxphotos`, Google Drive via `rclone`) plug in cleanly.

## 3. Non-Goals

- **Building a native iOS/Android camera app** from scratch.
- **Implementing `apple-photos` (`osxphotos`), Google Drive, Telegram, or Immich adapters** in this RFC (they can plug into `IngestAdapter` as optional extras later).
- **Mobile reel delivery / `reels/latest.mp4` publishing** (deferred to [RFC-0005](./0005-mobile-reel-access-and-delivery.md)).
- **Using `launchd` `WatchPaths`** (prone to noisy iCloud stub event storms) or cloud/serverless hosting.

## 4. Proposed Design

### Core Abstractions & File Layout

Standardize a symmetric iCloud Drive workspace (configurable via `.env` or CLI flags):

```text
~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/
├── inbox/          # RFC-0004: mobile drop folder (videos + optional <stem>.txt sidecars)
└── reels/          # RFC-0005 (reserved): rolling latest.mp4 & YYYY-MM.mp4 outputs
```

Add `src/one_sec/ingest.py` with a minimal, zero-dependency adapter protocol and incremental state store:

```python
@dataclass(frozen=True)
class IngestItem:
    rel_path: str              # POSIX path relative to local inbox_dir
    source: str                # e.g. "icloud-drive", "folder"
    source_id: str             # stable upstream ID (relative path + size/mtime or provider ID)
    caption: str | None = None # optional caption from sidecar or upstream metadata

@dataclass
class IngestResult:
    fetched: int = 0
    skipped: int = 0
    pending_cloud: int = 0     # evicted .icloud stubs not yet downloaded locally
    items: list[IngestItem] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

class IngestAdapter(Protocol):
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
```

### CLI Surface & Configuration (`config.py`, `cli.py`, `.env.example`)

Add environment variables (all optional):
- `ONE_SEC_SYNC_SOURCE` (default `icloud-drive`; valid: `icloud-drive`, `folder`)
- `ONE_SEC_SYNC_DIR` (default `~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/inbox` for `icloud-drive`)
- `ONE_SEC_INBOX_DIR` (default `media/inbox`)

Add CLI subcommand `one-sec sync`:
- `--source <icloud-drive|folder>`: ingestion adapter name.
- `--from-dir <path>`: override upstream source directory (overrides `ONE_SEC_SYNC_DIR`).
- `--inbox <path>`: local staging `inbox_dir` (default `ONE_SEC_INBOX_DIR` or `media/inbox`).
- `--manifest <path>`: path to `manifest.json` (default `manifest.json`); state file `.one-sec-ingest.json` and lockfile `.one-sec.lock` live alongside it.
- `--dry-run`: report what would be synced without copying files or mutating state.
- `--check`: run preflight diagnostics (verify source directory exists, count materialized vs evicted `.icloud` stub files, verify local inbox is writable) and exit `0` if healthy or `1` with actionable hints.

Extend `one-sec build`:
- Add optional `--sync`, `--source`, and `--from-dir` flags so `one-sec build media/inbox --sync` runs `sync -> scan -> select -> render` in one idempotent command (suitable for both manual use and `launchd`).

### Behavior & Data Flow

1. **iCloud Drive / Folder Adapter (`FolderIngestAdapter`)**
   - Walks `--from-dir` for supported video extensions (`.mp4`, `.mov`, `.m4v`, `.mkv`) plus detects macOS iCloud evicted stubs (`.*.icloud`).
   - **Dataless file hydration**: For materialized paths that may be APFS dataless on macOS Sonoma+, triggers hydration by reading the first 1 KiB (`with open(src, "rb") as f: f.read(1024)`) before copying. For unmaterialized `.filename.icloud` stub entries, increments `pending_cloud` and logs a clear warning instead of crashing `ffprobe`.
   - **Atomic staging**: Copies new/untracked videos (preserving original bytes and timestamps via `shutil.copy2`) to a dot-prefixed temp file in `inbox_dir` (ignored by `discover_videos()`) and calls `os.replace()` into `inbox_dir/<rel_path>`. If a sibling `<video_stem>.txt` exists in `--from-dir`, stages it alongside the video atomically as well.
   - **In-place mode**: If `from_dir.resolve() == inbox_dir.resolve()`, skips file copying and only runs hydration + sidecar detection + state tracking.
   - **Incremental state**: Persists `.one-sec-ingest.json` atomically (`source:source_id -> {rel_path, size, mtime_ns, synced_at}`) so subsequent runs skip already-staged clips in O(1) without re-copying.

2. **Universal Sidecar Captions & `--ai-note` Precedence (`scanner.py`, `selector.py`)**
   - Enforce strict note precedence: **Existing / Manual Note > Imported Sidecar Caption > AI Note**.
   - In `scanner.py`: when ingesting a candidate video, check for a sibling `<video_stem>.txt` (UTF-8). If non-empty (whitespace-collapsed, truncated to 60 chars) and `day_entry.note` is currently empty/`None`, populate `day_entry.note`. Never overwrite an existing note.
   - In `selector.py`: compute `needs_ai_note = ai_note and not (day.note and day.note.strip())` per day. Pass `needs_ai_note` into `_is_fast_path_eligible()`, `_is_single_frame_note_eligible()`, and prompt builders, and only write `day.note` when `needs_ai_note` is `True`. Days with mobile captions therefore keep their user note **and** remain eligible for the RFC-0002 zero-token fast path.

3. **Concurrency Lock & `launchd` Automation**
   - Guard `one-sec sync` and `one-sec build` with a non-blocking exclusive lock (`fcntl.flock(fd, LOCK_EX | LOCK_NB)`) on `.one-sec.lock` beside `manifest.json`. Overlapping runs exit cleanly with a clear message instead of racing on `manifest.json` or `.one-sec-cache`.
   - Document a ready-to-use `~/Library/LaunchAgents/com.one-sec.sync.plist` template using `StartCalendarInterval` (e.g., hourly or nightly), which macOS automatically coalesces on sleep/wake, alongside the 1-tap iOS Shortcut recipe (`Get Details of Photos Media -> Creation Date` → `Format Date yyyy-MM-dd_HHmmss` → `Save File` to `iCloud Drive/one-sec/inbox/` → optional `Ask for Input` → save `<stem>.txt`).

### Edge Cases & Failure Modes

- **Evicted `.icloud` placeholder files**: Never pass `.filename.icloud` to `ffprobe` or `scanner.py`; count them in `IngestResult.pending_cloud`, log a warning, and leave them out of `IngestState` so they are picked up automatically on the next run once downloaded.
- **iOS Share Sheet metadata stripping**: Because iOS Shortcuts can drop QuickTime `creationdate` on some share paths, the documented iOS Shortcut prefixes filenames with `YYYY-MM-DD_HHmmss_`, which `media.py`'s existing filename regex (`(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)`) already parses accurately.
- **Partial sync / interrupted copy**: Dot-prefixed temp files + `os.replace()` guarantee `scanner.py` never observes half-written videos.
- **Concurrent `launchd` + manual run**: Non-blocking `.one-sec.lock` prevents manifest corruption and exits with a clear error message.
- **Empty or oversized sidecar `.txt`**: Empty/whitespace-only sidecars are ignored; multi-line or >60-char sidecars are normalized to a single line and truncated to 60 characters to match `MAX_NOTE_LENGTH`.

## 5. Alternatives & Trade-offs

| Option | Pros | Cons | Decision |
| :--- | :--- | :--- | :--- |
| **iCloud Drive backbone (`inbox/` + `reels/`) + 1-tap iOS Shortcut + `IngestAdapter` protocol** | Zero extra Python deps; no macOS Full Disk Access / PhotoKit lock-screen issues; symmetric with RFC-0005 (`reels/latest.mp4` atomic overwrite); extensible to `apple-photos` / `gdrive` later | Requires one-time 5-step iOS Shortcut setup; must handle `.icloud` dataless stubs | **Chosen** |
| **Apple Photos album (`osxphotos`) as v1 primary** | Native Photos album + caption UX | Heavy dependency; `launchd` requires Full Disk Access + unlocked Mac for `--download-missing`; poor fit for RFC-0005 rolling `latest.mp4` overwrites | Deferred to future optional adapter |
| **Google Drive (`rclone`) / Telegram Bot** | Cross-platform / cloud-friendly; Telegram has great native captions | Telegram compresses video, strips `creation_time`, and caps Bot API downloads at 20 MB; Google Drive lacks native upload captions | Deferred to future optional adapters (Telegram strong candidate for RFC-0005 notifications) |
| **Google Photos API** | Familiar cloud photo library | Broad read/album scopes removed March 2025; Picker API blocks background sync | **Rejected** |

## 6. Implementation Plan

1. **Ingest Core & State (`src/one_sec/ingest.py`, `src/one_sec/config.py`, `.env.example`)**: Implement `IngestItem`, `IngestResult`, `IngestState` (`.one-sec-ingest.json`), `IngestAdapter` protocol, `FolderIngestAdapter` (hydration, `.icloud` stub detection, atomic staging of videos + `<stem>.txt` sidecars, `--dry-run`, `--check`), and file lock helper (`.one-sec.lock`).
2. **Sidecar Captions & `--ai-note` Precedence (`src/one_sec/scanner.py`, `src/one_sec/selector.py`)**: Load optional sibling `<video_stem>.txt` into `DayEntry.note` non-destructively in `scanner.py`; update `selector.py` so `--ai-note` skips days that already have a note and preserves zero-token fast-path eligibility.
3. **CLI Integration, Docs & Tests (`src/one_sec/cli.py`, `README.md`, `tests/test_ingest.py`, `tests/test_scanner.py`, `tests/test_selector.py`)**: Wire `one-sec sync` and `one-sec build --sync`, document the 1-tap iOS Shortcut recipe and `launchd` `StartCalendarInterval` plist in `README.md`, and add unit/integration tests covering all acceptance criteria.

## 7. Acceptance Criteria & Verification

- [x] `uv run pytest -v` passes all existing tests plus new tests in `tests/test_ingest.py`, `tests/test_scanner.py`, and `tests/test_selector.py`.
- [x] `one-sec sync --from-dir <src> --inbox <dst>` stages new videos and `<stem>.txt` sidecars atomically, skips already-synced files on repeat runs (`fetched=0, skipped=N`), and supports `--dry-run` without writing files.
- [x] Evicted `.icloud` placeholder files (e.g., `.IMG_0001.MOV.icloud`) are detected and reported in `pending_cloud` and `one-sec sync --check` without crashing `sync` or `scan`.
- [x] `one-sec scan` imports sibling `<video_stem>.txt` into `DayEntry.note` only when `note` is empty, and `one-sec select --ai-note` preserves existing mobile/manual notes while keeping short single-clip days with existing notes on the zero-token fast path.
- [x] Acquiring `.one-sec.lock` concurrently fails fast with a clear error message instead of racing on `manifest.json`.
- [x] `README.md` includes step-by-step setup instructions for the 1-tap iOS Shortcut and macOS `launchd` (`StartCalendarInterval`) automation.

## 8. Open Questions

*(None — design approved by repository owner.)*

## 9. Implementation Notes

- **Key files added / modified**:
  - `src/one_sec/ingest.py`: Added `IngestError`, `IngestLockError`, `IngestItem`, `IngestResult`, `IngestState` (`.one-sec-ingest.json`), `IngestAdapter` protocol, `workspace_lock` (`fcntl.flock` on `.one-sec.lock`), `FolderIngestAdapter` (`icloud-drive` / `folder`, APFS dataless hydration via 1 KiB read, `.*.icloud` stub detection, atomic staging for videos + `<stem>.txt` sidecars, in-place mode, `--dry-run`, `--check`), and `sync_inbox`.
  - `src/one_sec/config.py`, `src/one_sec/cli.py`, `.env.example`, `.gitignore`: Added `ONE_SEC_SYNC_SOURCE`, `ONE_SEC_SYNC_DIR`, `ONE_SEC_INBOX_DIR`, `one-sec sync`, `one-sec build --sync` (guarded by `.one-sec.lock`), and ignored `.one-sec-ingest.json` / `.one-sec.lock`.
  - `src/one_sec/scanner.py` & `src/one_sec/selector.py`: Added non-destructive `<stem>.txt` sidecar caption import into `DayEntry.note` and per-day `_needs_ai_note()` precedence (`Manual/Existing > Sidecar > AI`), keeping short single-clip days with existing notes on the zero-token fast path.
  - `README.md`: Documented `one-sec sync`, `one-sec build --sync`, sidecar precedence, 1-tap iOS Shortcut recipe, and optional macOS `launchd` (`StartCalendarInterval`) automation.
  - `tests/test_ingest.py`, `tests/test_cli.py`, `tests/test_scanner.py`, `tests/test_selector.py`: Added unit and CLI integration tests covering all acceptance criteria.
- **Verification**: Full suite `uv run pytest -v` passed (69/69 tests) and CLI smoke checks passed via independent Swarm verifier.
