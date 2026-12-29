# RFC-0005: Monthly & Yearly (YTD) Mobile Reel Delivery (iCloud Drive)

- **Status**: Implemented
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md), [RFC-0004](./0004-frictionless-mobile-ingestion.md)
- **Supersedes / Superseded by**: None

## 1. Summary

Having to manually pass `--from`/`--to` date ranges and copy rendered `.mp4` files to a phone adds unnecessary friction to an on-demand workflow. This RFC adds a minimal `one-sec deliver` command (and `one-sec build --sync --deliver` one-liner) that automatically renders and atomically publishes **monthly (`YYYY-MM.mp4`)** and **yearly/YTD (`YYYY.mp4`)** reels directly to `iCloud Drive/one-sec/reels/`, skipping unchanged periods via content fingerprints so only updated months and years are rebuilt and synced.

## 2. Problem & Goals

- **Zero-friction one-command routine**: Let the user run a single simple command (`uv run one-sec build --sync --deliver`) whenever they sit at their Mac — with no manual date flags or file paths required.
- **Automatic Monthly + YTD reels**: Always keep every active month (`YYYY-MM.mp4`) and year-to-date (`YYYY.mp4`) reel up to date, including cleanly finalizing the previous month when running across a month boundary.
- **No redundant re-encoding or iCloud re-uploads**: Reuse `.one-sec-cache/` across monthly and yearly renders (each day's segment is encoded once) and track period fingerprints in `.one-sec-deliver.json` so unchanged past months/years are skipped in O(1).
- **Safe mobile access**: Write outputs atomically into `iCloud Drive/one-sec/reels/` so iPhone Files App never observes partial `.mp4` files and every reel is private and user-owned.

## 3. Non-Goals

- **Push notifications or messaging bots** (Telegram, Slack, email, etc.).
- **Apple Photos album import** (`osascript` / `osxphotos` GUI automation).
- **Extra alias files like `latest.mp4`** (keep `reels/` strictly to clean `YYYY-MM.mp4` and `YYYY.mp4` files).
- **Background daemons or cloud/serverless hosting** (strictly on-demand local execution).
- **Public sharing feeds or streaming servers**.

## 4. Proposed Design

### Output Directory Layout

Symmetric with RFC-0004's `iCloud Drive/one-sec/inbox/`:

```text
~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/
├── inbox/              # RFC-0004: mobile video drop folder
└── reels/              # RFC-0005: delivered mobile-ready reels
    ├── 2026.mp4        # YTD / Yearly reel (all selected days in 2026)
    ├── 2026-11.mp4     # Monthly reel (all selected days in 2026-11)
    └── 2026-12.mp4     # Monthly reel (all selected days in 2026-12)
```

### Core Abstractions & Interfaces (`src/one_sec/deliver.py`)

```python
@dataclass(frozen=True)
class PeriodSpec:
    kind: Literal["month", "year"]
    label: str          # "2026-12" or "2026"
    date_from: str      # "2026-12-01" or "2026-01-01"
    date_to: str        # "2026-12-31" or "2026-12-31"
    filename: str       # "2026-12.mp4" or "2026.mp4"
    day_count: int

@dataclass
class DeliverResult:
    reels_dir: Path
    delivered: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    months_delivered: int = 0
    years_delivered: int = 0
```

- **`discover_periods(manifest)`**: Scans all days in `manifest.days` with `day.selected is not None`, groups them by `YYYY-MM` (monthly) and `YYYY` (yearly/YTD), and returns sorted `PeriodSpec` objects (months first, then years — so yearly renders hit 100% `.one-sec-cache/` hits from the monthly passes).
- **`compute_period_fingerprint(manifest, period, *, font_path)`**: Computes a deterministic SHA-256 hash over the period's sorted selected days (`date`, `path`, `source_sha256`, `start_sec`, `duration_sec`, `overlay_position`, `note`) plus `font_path` and `RENDER_CACHE_VERSION`.
- **`DeliverState` (`.one-sec-deliver.json`)**: Stored beside `manifest.json` (gitignored), saved atomically via temp file + `os.replace()`. Maps `period.label -> {"fingerprint", "filename", "day_count", "delivered_at"}`.
- **`deliver_reels(manifest_path, reels_dir, ...)`**:
  1. Acquires `.one-sec.lock` (unless `hold_lock=False`, e.g., when called from `one-sec build`).
  2. Discovers all monthly and yearly periods with selected days. If none exist, raises `DeliverError` with a clear message.
  3. For each period:
     - Computes its fingerprint. If not `--force`, fingerprint matches `.one-sec-deliver.json`, and `reels_dir / period.filename` exists with size > 0 → skip (`skipped.append(period.label)`).
     - If `--dry-run`, logs the planned render/delivery without writing files or mutating state.
     - Otherwise, calls `render_reel(manifest_path, dest_path, date_from=period.date_from, date_to=period.date_to, ...)` (`render_reel` already writes to a dot-prefixed temp file in `dest_path.parent` and atomically `os.replace()`s into `dest_path`, preventing iCloud from syncing half-written files).
     - Updates `.one-sec-deliver.json` atomically after each delivered period so partial runs never lose progress.

### Configuration & CLI Surface (`config.py`, `cli.py`, `.env.example`, `.gitignore`)

- Add `DEFAULT_ICLOUD_REELS_DIR = Path("~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels")` and env var `ONE_SEC_REELS_DIR` (resolved with `~` expansion via `resolve_reels_dir()`).
- Add `.one-sec-deliver.json` to `.gitignore`.
- Add `one-sec deliver` subcommand:
  - `--manifest <path>` (default `manifest.json`)
  - `--reels-dir <path>` (default `ONE_SEC_REELS_DIR` or `DEFAULT_ICLOUD_REELS_DIR`)
  - `--font`, `--cache-dir`, `--workers`
  - `--dry-run`: preview which `YYYY-MM.mp4` and `YYYY.mp4` reels would be built or skipped.
  - `--force`: rebuild and re-deliver all periods even if fingerprints match.
- Simplify `one-sec build`:
  - Make positional `inbox_dir` optional (`nargs="?"`, default `None` → resolved via `resolve_inbox_dir()` i.e. `ONE_SEC_INBOX_DIR` or `media/inbox`).
  - Add `--deliver` (flag) and `--reels-dir <path>`.
  - When `--deliver` is passed, run `sync (if --sync) -> scan -> select -> deliver` (delivering `YYYY-MM.mp4` and `YYYY.mp4` directly to `reels_dir`, skipping the separate monolithic `output/reel.mp4`).
  - Result: the user's entire monthly/on-demand workflow becomes one short command:
    ```bash
    uv run one-sec build --sync --deliver
    ```

### Edge Cases & Failure Modes

- **Crossing a month or year boundary**: If the user adds late-December and early-January clips and runs `one-sec build --sync --deliver` in January, `2026-12.mp4`, `2026.mp4`, `2027-01.mp4`, and `2027.mp4` all have updated fingerprints and are rebuilt automatically; earlier unchanged months (e.g., `2026-11.mp4`) are skipped.
- **Target file deleted from iCloud Drive**: Even if `.one-sec-deliver.json` has a matching fingerprint, if `reels_dir / period.filename` is missing or 0 bytes, `deliver_reels` rebuilds and restores it automatically.
- **No selected days**: Fails fast with a clear `DeliverError` message.
- **Concurrent runs**: Reuses `.one-sec.lock` (`hold_lock=False` inside `build` to prevent self-deadlock).

## 5. Alternatives & Trade-offs

| Option | Pros | Cons | Decision |
| :--- | :--- | :--- | :--- |
| **iCloud Drive `reels/` (`YYYY-MM.mp4` + `YYYY.mp4`) + `build --sync --deliver`** | Zero extra deps; dead-simple one-command workflow; atomic overwrite with no duplicate clutter; 100% cache reuse across month & year reels | Watched via iPhone Files App (or 1-tap Shortcut) rather than Photos library | **Chosen** |
| **Telegram Bot `sendVideo` push** | Instant mobile push notification | Extra bot token/chat config; 50 MB Bot API cap breaks yearly YTD reels | Rejected (Non-Goal) |
| **Apple Photos `"one-sec Reels"` import** | Native Photos App viewing | Cannot overwrite existing videos cleanly (creates duplicates); macOS AppleScript timeouts & permissions | Rejected (Non-Goal) |

## 6. Implementation Plan

1. **Config & Deliver Core (`src/one_sec/config.py`, `src/one_sec/deliver.py`, `.env.example`, `.gitignore`)**: Add `ONE_SEC_REELS_DIR` / `resolve_reels_dir()`, implement `PeriodSpec`, `DeliverResult`, `DeliverState` (`.one-sec-deliver.json`), `discover_periods()`, `compute_period_fingerprint()`, and `deliver_reels()` reusing `render_reel()` and `workspace_lock()`.
2. **CLI Integration (`src/one_sec/cli.py`)**: Add `one-sec deliver`, make `one-sec build`'s `inbox_dir` optional (defaulting to `ONE_SEC_INBOX_DIR` / `media/inbox`), and wire `one-sec build --deliver` / `--reels-dir`.
3. **Tests & Docs (`tests/test_deliver.py`, `tests/test_cli.py`, `README.md`)**: Add unit and end-to-end FFmpeg tests covering multi-month/multi-year discovery, incremental skip on unchanged periods, cross-month updates, deleted-file recovery, `--dry-run`, `--force`, and `build --sync --deliver`; update `README.md` with the one-command workflow and iPhone viewing tip.

## 7. Acceptance Criteria & Verification

- [x] `uv run pytest -v` passes all existing tests plus new tests in `tests/test_deliver.py` and `tests/test_cli.py`.
- [x] `one-sec deliver --manifest <m> --reels-dir <dir>` generates playable `1920x1080` 30fps `YYYY-MM.mp4` and `YYYY.mp4` reels for every month and year in the manifest, with yearly renders achieving cache hits from monthly renders.
- [x] Running `one-sec deliver` a second time with no manifest changes skips all periods (`delivered=[]`, `skipped=[...]`), while editing/adding a day in one month rebuilds only that month and its parent year.
- [x] Deleting an already-delivered `.mp4` from `reels_dir` causes the next `one-sec deliver` run to restore it automatically.
- [x] `one-sec deliver --dry-run` prints planned outputs without creating files or mutating `.one-sec-deliver.json`.
- [x] `one-sec build --sync --deliver` works without requiring a positional `inbox_dir` argument and runs cleanly without `.one-sec.lock` deadlock.

## 8. Open Questions

*(None — scope aligned directly with user preference for minimal Monthly + YTD iCloud Drive delivery.)*

## 9. Implementation Notes

- **Key files added / modified**:
  - `src/one_sec/deliver.py`: Added `DeliverError`, `PeriodSpec`, `DeliverResult`, atomic `DeliverState` (`.one-sec-deliver.json`), `discover_periods()` (sorted months before years for 100% cache reuse), `compute_period_fingerprint()`, and `deliver_reels()` (with `.one-sec.lock`, incremental skipping, missing/0-byte file recovery, `--dry-run`, and `--force`).
  - `src/one_sec/config.py`, `src/one_sec/cli.py`, `.env.example`, `.gitignore`: Added `DEFAULT_ICLOUD_REELS_DIR`, `ONE_SEC_REELS_DIR`, `resolve_reels_dir()`, `one-sec deliver`, optional `inbox_dir` + `--deliver` / `--reels-dir` on `one-sec build` (`hold_lock=False`), and `.one-sec-deliver.json` in `.gitignore`.
  - `README.md`: Documented `uv run one-sec build --sync --deliver`, `one-sec deliver`, `ONE_SEC_REELS_DIR`, and iPhone Files App viewing.
  - `tests/test_deliver.py`, `tests/test_cli.py`: Added unit and end-to-end FFmpeg tests covering multi-month/multi-year delivery, cache reuse, incremental skipping, single-month edit invalidation, deleted-file recovery, `--dry-run`, `--force`, and `build --sync --deliver`.
- **Verification**: Full suite `uv run pytest -v` passed (77/77 tests) and CLI smoke checks passed via independent Swarm verifier.
