# one-sec

> A personal, subscription-free "1 second everyday" video journal — designed to stay present and own every clip.

**Current Release:** `v0.1.0` · **Workflow:** RFC-first ([`rfcs/`](./rfcs/README.md), [`AGENTS.md`](./AGENTS.md))

## What Is This?

`one-sec` is a local-first, manifest-driven CLI that turns a folder of raw daily videos into a continuous `1920x1080` (16:9) video reel:

- **Token-efficient AI selection**: Automatically uses a zero-token fast path for short single-clip days (`<= 2.0s`) and compact timestamped JPEG contact sheets for longer or multi-clip days — cutting Gemini token usage by >90% while picking the best clip, 1.0-second window, non-occluding `overlay_position`, and optional `--ai-note`. Full raw video upload remains available via `--mode video`.
- **Non-destructive & editable**: Every decision lives in a human-readable `manifest.json`. Tweak timestamps, notes, or corners anytime and set `"locked": true` to protect manual choices.
- **Cinematic 16:9 rendering**: Normalizes portrait and landscape phone footage into `1920x1080` 30fps H.264 with blurred background fill, date stamps, optional notes, and loudness-normalized ambient audio with 30ms micro-fades.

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
```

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
