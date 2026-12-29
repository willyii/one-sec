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
