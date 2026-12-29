# one-sec

**English** | [简体中文](./README.zh-CN.md)

Inspired by Cesar Kuriyama's TED Talk, [*One second every day*](https://www.ted.com/talks/cesar_kuriyama_one_second_every_day) ([YouTube](https://www.youtube.com/watch?v=7uN4I1wEOXE)), `one-sec` is a local-first, subscription-free video journal. You keep 100% ownership of your clips on your Mac and iCloud Drive, let Gemini pick the best daily highlights (with >90% token savings via contact sheets and a zero-token short-clip fast path), and automatically render cinematic 16:9 monthly and yearly reels ready to watch on your phone.

## Getting Started

### How It Works

```text
iPhone (drop clips anytime) ──▶ iCloud Drive/one-sec/inbox/
                                         │
                                  run ./run.sh on Mac
                                         │
iPhone Files App (watch)    ◀── iCloud Drive/one-sec/reels/
                                  ├── 2026.mp4      (YTD)
                                  └── 2026-12.mp4   (Monthly)
```

### Quick Start (Prerequisites)

- [uv](https://docs.astral.sh/uv/) (manages Python 3.11+ automatically)
- `ffmpeg` and `ffprobe` (`brew install ffmpeg`)
- A Google [Gemini API key](https://aistudio.google.com/apikey)

### Install & Configure

```bash
git clone https://github.com/willyii/one-sec.git
cd one-sec
uv sync

cp .env.example .env
# Edit .env and set GEMINI_API_KEY=...
```

Create your iCloud Drive drop folder (once):

```bash
mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/one-sec/inbox"
```

### One-Command Run

Drop videos from your iPhone into **Files → iCloud Drive → `one-sec` → `inbox`**, then run:

```bash
./run.sh
```

That's it. `./run.sh` runs `uv run one-sec build --sync --deliver --adaptive` — syncing new clips, letting AI pick adaptive `1.5s–3.0s` highlights for new days, and writing updated `YYYY-MM.mp4` and `YYYY.mp4` reels into **iCloud Drive → `one-sec` → `reels`**. Unchanged past months are skipped automatically.

> Prefer a local folder without iCloud? Run `uv run one-sec build ./path/to/videos --out output/reel.mp4`.

## Common Customizations

Pass any flag directly to `./run.sh` (or set the matching variable in `.env`):

| Want to… | Example |
| :--- | :--- |
| **Use a fixed 1s or 2s cut instead of adaptive** | `uv run one-sec build --sync --deliver --clip-duration 2.0` *(or `1.0`)* |
| **Tune adaptive duration range (`1.5s–3.0s` default)** | `./run.sh --min-duration 1.5 --max-duration 3.0` *(pair with `--mode video` for motion/audio pacing)* |
| **Add short AI captions per day** | `./run.sh --ai-note` |
| **Add your own caption from mobile** | Save a matching `<video_stem>.txt` next to the video *(always takes priority over `--ai-note`)* |
| **Hand-edit a day's clip or note** | Edit `manifest.json` and set `"locked": true` so future runs never overwrite it |
| **Reset local state & rebuild from scratch** | `./reset.sh` *(add `--all` to also clear delivered reels; never touches `.env` or iCloud `inbox/`)* |

## Advanced Reference

<details>
<summary><strong>Why <code>one-sec</code>? (Design Highlights)</strong></summary>

- **Zero lock-in, 100% local**: Your raw clips and reels stay on your Mac and iCloud Drive. Every cut lives in a plain `manifest.json` you can edit or lock anytime.
- **Token-efficient AI curation**: Short single-clip days use a zero-token fast path; longer or multi-clip days use compact timestamped contact sheets (>90% fewer Gemini tokens) to choose the best clip, window, and non-occluding date corner.
- **Cinematic 16:9 rendering**: Normalizes portrait and landscape phone clips into `1920x1080` 30fps MP4s with blurred background fill, date/note overlays, and smooth loudness-normalized audio.
- **Incremental monthly & YTD delivery**: Reuses per-day segment caches across monthly (`YYYY-MM.mp4`) and yearly (`YYYY.mp4`) reels and skips unchanged periods automatically.

</details>

<details>
<summary><strong>1-Tap iOS Shortcut Setup (Optional)</strong></summary>

Create a Shortcut in the Apple **Shortcuts** app (enable **Show in Share Sheet** for *Media*) so saving a clip preserves its capture date and optionally attaches a caption:

1. **Receive** *Media* input from Share Sheet (or **Select Photos** for a Home Screen icon).
2. **Get Details of Photos Media** → **Creation Date** of *Shortcut Input*.
3. **Format Date** → Custom format `yyyy-MM-dd_HHmmss`.
4. **Save File** → Save *Shortcut Input* to `iCloud Drive/one-sec/inbox/` with **Subpath** `<Formatted Date>.<File Extension>` (turn off *Ask Where to Save*).
5. *(Optional caption)* **Ask for Input** (Text) → **If** *Provided Input* has any value → **Save File** (*Provided Input*) to `iCloud Drive/one-sec/inbox/` with **Subpath** `<Formatted Date>.txt`.

</details>

<details>
<summary><strong>Individual CLI Commands</strong></summary>

Every stage can also be run independently:

```bash
uv run one-sec sync --check          # Check iCloud folder & pending .icloud stubs
uv run one-sec sync --dry-run        # Preview new clips to stage
uv run one-sec sync                  # Pull new clips into media/inbox
uv run one-sec scan ./media/inbox    # Index videos & <stem>.txt captions into manifest.json
uv run one-sec select --ai-note      # Run AI selection (--mode auto|contact-sheet|video)
uv run one-sec render --from 2026-12-01 --to 2026-12-31 --out output/dec.mp4
uv run one-sec deliver --dry-run     # Preview which YYYY-MM.mp4 & YYYY.mp4 reels will update
uv run one-sec deliver               # Render & publish changed monthly/yearly reels
```

</details>

<details>
<summary><strong>Environment Variables (<code>.env</code>)</strong></summary>

See [`.env.example`](./.env.example) for the full template:

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | *(required for AI select)* | Google Gemini API key |
| `ONE_SEC_MODEL` | `gemini-2.5-flash` | Gemini model name |
| `ONE_SEC_FONT` | *(auto system CJK/Latin font)* | Custom `.ttf`/`.ttc` font for overlays |
| `ONE_SEC_CLIP_DURATION` | `1.0` | Fixed clip duration (`0.5`–`5.0` sec) |
| `ONE_SEC_MIN_DURATION` / `ONE_SEC_MAX_DURATION` | `1.5` / `3.0` | Bounds for `--adaptive` mode |
| `ONE_SEC_SHORT_THRESHOLD_SEC` | *dynamic* | Zero-token fast path cutoff (`0` disables) |
| `ONE_SEC_SYNC_DIR` | `~/Library/Mobile Documents/.../one-sec/inbox` | Upstream mobile drop folder |
| `ONE_SEC_INBOX_DIR` | `media/inbox` | Local staging folder |
| `ONE_SEC_REELS_DIR` | `~/Library/Mobile Documents/.../one-sec/reels` | Output folder for `YYYY-MM.mp4` & `YYYY.mp4` |

</details>

<details>
<summary><strong>Optional macOS <code>launchd</code> Schedule</strong></summary>

`one-sec` is designed to be run on-demand via `./run.sh`, but if you prefer scheduled syncing on macOS, save a `StartCalendarInterval` plist to `~/Library/LaunchAgents/com.one-sec.sync.plist` pointing `ProgramArguments` at `/path/to/one-sec/run.sh` (or `uv run one-sec sync`) and load it with:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.one-sec.sync.plist
```

Concurrent runs are automatically protected by `.one-sec.lock`.

</details>

## Development & Architecture

```bash
uv run pytest -v
```

This repository uses an RFC-first workflow — see [`rfcs/README.md`](./rfcs/README.md) for all design docs and [`AGENTS.md`](./AGENTS.md) for contribution rules.

## License

Licensed under the [MIT + No Capture License (MITNC-1.1)](./LICENSE) (`LicenseRef-MITNC-1.1`).
