# one-sec

> A personal, subscription-free "1 second everyday" video journal — designed to stay present and own every clip.

**Current Release:** `v0.1.0` · **Workflow:** RFC-first ([`rfcs/`](./rfcs/README.md), [`AGENTS.md`](./AGENTS.md))

## What Is This?

`one-sec` is a local-first, manifest-driven CLI that turns a folder of raw daily videos into a continuous `1920x1080` (16:9) video reel:

- **Token-efficient AI selection**: Automatically uses a zero-token fast path for short single-clip days (dynamically scaled to `max(2.0, target_upper + 1.0)` when `--short-threshold` is unset) and compact timestamped JPEG contact sheets for longer or multi-clip days — cutting Gemini token usage by >90% while picking the best clip, configurable clip window (`1.0s` default, or `--adaptive` `1.5s–3.0s`), non-occluding `overlay_position`, and optional `--ai-note`. Full raw video upload remains available via `--mode video`.
- **Non-destructive & editable**: Every decision lives in a human-readable `manifest.json`. Tweak timestamps, notes, or corners anytime and set `"locked": true` to protect manual choices.
- **Cinematic 16:9 rendering**: Normalizes portrait and landscape phone footage into `1920x1080` 30fps H.264 with blurred background fill, date stamps, optional notes, and loudness-normalized ambient audio with smooth edge micro-fades (`30ms` on `< 1.5s` clips, `45–60ms` on `>= 1.5s` clips).

## Quick Start

### 1. Prerequisites

- [uv](https://docs.astral.sh/uv/) (Python 3.11+ managed automatically)
- `ffmpeg` and `ffprobe` on `PATH` (`brew install ffmpeg`)

```bash
cp .env.example .env
# Add your GEMINI_API_KEY to .env
uv sync
```

### 2. Run the Pipeline

```bash
# One-shot: scan -> AI select -> render 16:9 reel
uv run one-sec build ./media/inbox --out output/reel.mp4

# Optionally let AI draft a short note per day
uv run one-sec build ./media/inbox --ai-note --out output/reel.mp4

# Or run each stage individually
uv run one-sec scan ./media/inbox
uv run one-sec select --ai-note
uv run one-sec render --from 2026-12-01 --to 2026-12-31 --out output/dec-2026.mp4

# Customize selection strategy (`auto` default, `contact-sheet`, or legacy `video`)
uv run one-sec select --mode auto --short-threshold 2.0
uv run one-sec select --mode video  # upload full raw videos via Gemini File API

# Flexible clip duration (fixed 2.0s recommended for monthly reels)
uv run one-sec build ./media/inbox --clip-duration 2.0 --out output/monthly-2s.mp4

# Opt-in AI-adaptive clip duration (snapped to 0.5s increments within [min, max])
uv run one-sec select --adaptive --min-duration 1.5 --max-duration 3.0
uv run one-sec select --adaptive --mode video  # most accurate for audio/motion-aware pacing
```

### 3. Flexible Clip Duration Options

Both `one-sec select` and `one-sec build` support configurable clip durations (while `one-sec render` always renders the exact `duration_sec` recorded per day in `manifest.json`):

| CLI Flag | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--clip-duration <sec>` | `ONE_SEC_CLIP_DURATION` | `1.0` | Fixed target clip duration in seconds (valid range `0.5`–`5.0`). Cannot be combined with `--adaptive`. |
| `--adaptive` | *(CLI flag only)* | `False` | Let Gemini pick per-day durations within `[--min-duration, --max-duration]`, snapped to `0.5s` increments. |
| `--min-duration <sec>` | `ONE_SEC_MIN_DURATION` | `1.5` | Lower bound for `--adaptive` mode (`0.5 <= min <= max <= 5.0`). |
| `--max-duration <sec>` | `ONE_SEC_MAX_DURATION` | `3.0` | Upper bound for `--adaptive` mode (`0.5 <= min <= max <= 5.0`). |
| `--short-threshold <sec>` | `ONE_SEC_SHORT_THRESHOLD_SEC` | *dynamic* | Zero-token fast path threshold. When unset, scales automatically to `max(2.0, target_upper + 1.0)` (e.g., `2.0s` for `1.0s` clips, `3.0s` for `2.0s` clips, `4.0s` for `--adaptive --max-duration 3.0`). Set to `0` to disable. |

> **Tip:** In `contact-sheet` mode, `--adaptive` uses coarse visual scene-tier sizing (static scenery toward `--min-duration`, active motion toward `--max-duration`). For the most accurate audio- and motion-aware adaptive pacing, pair `--adaptive` with `--mode video`.

### 4. Mobile Ingestion (`one-sec sync`) & Sidecar Captions

Eliminate manual AirDropping by dropping iPhone clips into `iCloud Drive/one-sec/inbox/` and pulling them incrementally into your local workspace:

```bash
# Preflight check (verifies source folder, counts pending .icloud stubs, checks inbox)
uv run one-sec sync --check

# Preview what would be copied without mutating files or state
uv run one-sec sync --dry-run

# Sync new clips + <stem>.txt sidecars from iCloud Drive into ./media/inbox
uv run one-sec sync

# Override adapter or directories
uv run one-sec sync --source folder --from-dir ~/Desktop/clips --inbox ./media/inbox

# Full end-to-end pipeline: sync -> scan -> select -> render
uv run one-sec build ./media/inbox --sync --out output/reel.mp4

# One-command monthly/YTD routine: sync -> scan -> select -> deliver to iCloud Drive
uv run one-sec build --sync --deliver
```

| CLI Flag | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--source <name>` | `ONE_SEC_SYNC_SOURCE` | `icloud-drive` | Ingestion adapter (`icloud-drive` or `folder`). |
| `--from-dir <path>` | `ONE_SEC_SYNC_DIR` | `~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/inbox` | Upstream folder to pull videos and sidecars from. |
| `--inbox <path>` | `ONE_SEC_INBOX_DIR` | `media/inbox` | Local staging inbox directory. |
| `--dry-run` | *(CLI flag only)* | `False` | Report what would be synced without copying files or updating `.one-sec-ingest.json`. |
| `--check` | *(CLI flag only)* | `False` | Run preflight diagnostics and exit `0` if healthy or `1` with actionable hints. |

#### Sidecar Captions (`<video_stem>.txt`) & Note Precedence

Place a UTF-8 text file alongside any video with the same filename stem (e.g., `2026-12-28_183000.mov` + `2026-12-28_183000.txt`). During `one-sec scan`, non-empty sidecars are whitespace-normalized, truncated to 60 characters, and imported into `DayEntry.note`.

Note precedence is strictly enforced:

> **Manual / Existing Note > Imported Sidecar Caption > AI Note (`--ai-note`)**

`one-sec scan` never overwrites an existing note, and `one-sec select --ai-note` skips caption generation for any day that already has a note (keeping short single-clip days with mobile captions on the zero-token fast path).

#### 1-Tap iOS Shortcut Setup

Create a Shortcut in the Apple **Shortcuts** app (enable **Show in Share Sheet** for *Media*):

1. **Receive** *Media* input from Share Sheet (or use **Select Photos** for a Home Screen button).
2. **Get Details of Photos Media** → **Creation Date** of *Shortcut Input*.
3. **Format Date** → Custom format `yyyy-MM-dd_HHmmss` (preserves capture date even if iOS strips QuickTime metadata on export).
4. **Save File** → Save *Shortcut Input* to `iCloud Drive/one-sec/inbox/` with **Subpath** set to `<Formatted Date>.<File Extension>` (disable *Ask Where to Save*).
5. *(Optional caption)* **Ask for Input** (Text, prompt `"Caption (optional)"`) → **If** *Provided Input* has any value → **Save File** (*Provided Input*) to `iCloud Drive/one-sec/inbox/` with **Subpath** `<Formatted Date>.txt`.

#### Optional macOS `launchd` Automation

`one-sec` works great on-demand (e.g., running `one-sec build --sync` once a month or whenever you want a fresh reel). If you prefer hands-free periodic syncing on macOS, you can optionally install a `launchd` job using `StartCalendarInterval` (which macOS safely coalesces across sleep/wake, unlike noisy `WatchPaths`):

1. Save the following plist to `~/Library/LaunchAgents/com.one-sec.sync.plist` (replace `<USER>` and `<REPO_PATH>`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.one-sec.sync</string>
  <key>WorkingDirectory</key>
  <string>/Users/&lt;USER&gt;/&lt;REPO_PATH&gt;</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/uv</string>
    <string>run</string>
    <string>one-sec</string>
    <string>sync</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>22</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>/tmp/one-sec-sync.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/one-sec-sync.err.log</string>
</dict>
</plist>
```

2. Load it with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.one-sec.sync.plist`. Overlapping runs are automatically prevented by `.one-sec.lock`.

### 5. Monthly & Yearly (YTD) Mobile Reel Delivery (`one-sec deliver`)

Publish monthly (`YYYY-MM.mp4`) and yearly/YTD (`YYYY.mp4`) reels directly to `iCloud Drive/one-sec/reels/` so you can watch them anytime on your iPhone with zero manual date flags or file copying:

```bash
# One-command routine (sync -> scan -> select -> deliver monthly & YTD reels)
uv run one-sec build --sync --deliver

# Deliver directly from an existing manifest.json
uv run one-sec deliver

# Preview which monthly/yearly reels would be rebuilt or skipped
uv run one-sec deliver --dry-run

# Force rebuild all monthly and yearly reels
uv run one-sec deliver --force

# Deliver to a custom folder
uv run one-sec deliver --reels-dir ~/Desktop/reels
```

| CLI Flag | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `--reels-dir <path>` | `ONE_SEC_REELS_DIR` | `~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels` | Destination folder for `YYYY-MM.mp4` and `YYYY.mp4` reels. |
| `--dry-run` | *(CLI flag only)* | `False` | Preview planned deliveries without writing files or mutating `.one-sec-deliver.json`. |
| `--force` | *(CLI flag only)* | `False` | Rebuild and re-deliver all periods even if fingerprints match. |

- **Incremental & cache-friendly**: Monthly reels are rendered first and yearly/YTD reels reuse 100% of `.one-sec-cache/` segments. Period fingerprints are tracked in `.one-sec-deliver.json` so unchanged past months/years are skipped automatically; if a `.mp4` is deleted from `reels/`, the next run restores it.
- **Watching on iPhone**: Open the **Files** app → **iCloud Drive** → **one-sec** → **reels** and tap any `YYYY-MM.mp4` or `YYYY.mp4` to play (or add `reels/` to Favorites / a 1-tap Home Screen Shortcut).

## Test

```bash
uv run pytest -v
```

## Development Workflow

This project follows an RFC-driven workflow adapted from `nano-harness`:

1. **Draft an RFC** in `rfcs/` using [`.agents/skills/draft-rfc/SKILL.md`](./.agents/skills/draft-rfc/SKILL.md) and [`rfcs/0000-template.md`](./rfcs/0000-template.md).
2. **Review & Approve** (`Status: Approved`) before writing implementation code.
3. **Implement & Verify** using [`.agents/skills/implement-rfc/SKILL.md`](./.agents/skills/implement-rfc/SKILL.md).

See [`AGENTS.md`](./AGENTS.md) and [`rfcs/README.md`](./rfcs/README.md) for the full workflow and rules.
