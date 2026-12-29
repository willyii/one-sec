# RFC-0002: Token-Efficient AI Selection (Short-Clip Fast Path & Contact Sheets)

- **Status**: Implemented
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md)
- **Supersedes / Superseded by**: None

## 1. Summary

Uploading full raw videos to the Gemini File API consumes ~260–300 tokens per second of footage and adds upload/transcoding latency, quickly exhausting free-tier quotas on longer phone clips. This RFC introduces a two-tier token-efficiency strategy in `one-sec select`: (1) a zero-token fast path for short single-clip days (`<= 2.0s`), and (2) local FFmpeg timestamped contact-sheet image grids instead of full video uploads for longer or multi-clip days, cutting token usage by >90% while preserving clip selection, overlay corner placement, and optional `--ai-note` quality.

## 2. Problem & Goals

- **Eliminate wasted API calls on short clips**: When a day has only 1 clip that is already `<= 2.0s` (and `--ai-note` is not requested), calling a multimodal LLM adds latency and cost for negligible gain.
- **Slash token consumption on longer videos**: Keep per-day Gemini token usage in the hundreds (instead of tens of thousands) so free-tier quotas comfortably support a full month or year of daily clips.
- **Remove File API upload/polling overhead**: Sending compact JPEG contact sheets inline avoids uploading multi-megabyte raw videos and waiting for remote transcoding.
- **Keep full-video mode opt-in**: Allow power users to force raw video upload (`--mode video`) when audio cues or fine motion matter.

## 3. Non-Goals

- **Audio-based highlight detection** (e.g., speech transcription or laughter detection in contact-sheet mode).
- **Local CV/ML models** (e.g., OpenCV face detection or local CLIP scoring).
- **Cloud ingestion or Apple Photos sync** (deferred to a separate RFC).
- **Changes to `manifest.json` schema version** (v1 schema remains backwards-compatible; only `source: "auto"` is added alongside `"ai"` and `"manual"`).

## 4. Proposed Design

### Core Abstractions & CLI Surface

Extend `one-sec select` (and `one-sec build`) with two optional flags:

- `--mode {auto,contact-sheet,video}` (default: `auto`)
  - `auto`: Use the zero-token fast path when eligible; otherwise use `contact-sheet`.
  - `contact-sheet`: Always generate timestamped JPEG contact sheets (skips short-clip fast path only if `--ai-note` or multiple candidates require Gemini).
  - `video`: Legacy RFC-0001 behavior (upload full raw video via Gemini File API).
- `--short-threshold <seconds>` (default: `2.0`, configurable via `ONE_SEC_SHORT_THRESHOLD_SEC`)

### Behavior & Data Flow

#### Tier 1: Zero-Token Short-Clip Fast Path

A day qualifies for the fast path when **all** of the following hold:
1. `--mode` is `auto` (not `video`).
2. `len(day.candidates) == 1`.
3. `candidate.duration_sec <= short_threshold` (default `2.0s`).
4. `--ai-note` is **not** set.

When eligible:
- Skip Gemini completely (0 tokens, 0 network calls).
- Compute centered start timestamp:
  - If `duration_sec <= 1.0`: `start_sec = 0.0`, `duration_sec = actual_duration`.
  - Else: `start_sec = round((duration_sec - 1.0) / 2.0, 2)`, `duration_sec = 1.0`.
- Save `Selection` with `source = "auto"`, `overlay_position = "bottom_left"`, `ai_reason = "Short single clip (<= 2.0s); auto-centered without LLM."`.

*(If `--ai-note` IS set on a short single clip, extract a single centered keyframe JPEG and send it inline to Gemini to generate the note + `overlay_position` at ~260 tokens.)*

#### Tier 2: Timestamped Contact-Sheet Selection

For days that require Gemini (multiple clips, or a single clip `> short_threshold`):
1. For each candidate clip, run local `ffmpeg` to sample `N` evenly spaced frames: `3x3` (9 frames) for clips `<= 20s`, and `4x4` (16 frames) for clips `> 20s` (clamped so interval `>= 1.0s` for shorter clips).
2. Burn a small high-contrast timestamp label (e.g., `04.5s`) onto each tile and assemble into a single compact JPEG (`~1280px` wide, quality `80`, typically `80–180 KB`) in a temporary directory.
3. Send the candidate contact-sheet JPEG(s) inline as `types.Part.from_bytes(data=..., mime_type="image/jpeg")` alongside the structured prompt asking Gemini for:
   - `selected_index` (which candidate's contact sheet looks best),
   - `start_sec` (based on the timestamp printed on the chosen tile),
   - `overlay_position` (based on subject/face placement in that tile),
   - `reason`, and optional `note` (`--ai-note`).
4. Clean up temporary JPEG files in `finally`, validate/clamp `start_sec`, and save atomically to `manifest.json` with `source = "ai"`.

### Edge Cases & Failure Modes

- **Very long video (e.g., 5+ minutes)**: Cap total tiles per clip (e.g., max `16` tiles in a `4x4` grid) so token usage stays strictly bounded regardless of raw video length.
- **Rotated phone footage**: Rely on FFmpeg auto-rotation before scaling/tiling so thumbnails appear right-side-up for Gemini.
- **FFmpeg contact-sheet failure**: Surface a clear per-day error without corrupting `manifest.json`, preserving atomic per-day progress.
- **No `GEMINI_API_KEY` when all pending days qualify for the fast path**: Succeed without requiring an API key! Only enforce `GEMINI_API_KEY` when at least one day actually needs Gemini.

## 5. Alternatives & Trade-offs

| Option | Pros | Cons | Decision |
| :--- | :--- | :--- | :--- |
| **Short-clip fast path + FFmpeg Contact Sheet (`auto`)** | >90% token reduction, no File API upload/polling latency, works on free tier, keeps `--mode video` fallback | Loses audio cues and sub-second motion nuances between sampled frames | **Chosen** |
| **Downsampled low-FPS proxy video (360p, 0.5fps)** | Preserves video container workflow | Still requires File API upload + remote transcoding wait; more tokens than 1 JPEG | Rejected |
| **Always upload raw video (RFC-0001 default)** | Highest visual + audio fidelity | Prohibitive token cost on long clips; slow upload/polling | Kept as opt-in `--mode video` |

## 6. Implementation Plan

1. **Contact-Sheet Generator (`src/one_sec/media.py`)**: Add `generate_contact_sheet(video_path, duration_sec, out_path, max_tiles=12)` using FFmpeg `fps`/`select`, `drawtext` timestamp per tile, and `tile` filter, with unit tests verifying output JPEG dimensions and cleanup.
2. **Short-Clip Fast Path & Inline Image Selection (`src/one_sec/selector.py`)**: Implement Tier 1 fast path (`source="auto"`), lazy API key check, Tier 2 inline JPEG contact-sheet inference, and `--mode` / `--short-threshold` plumbing in `cli.py` and `config.py`.
3. **Tests & Docs**: Add unit tests for fast-path eligibility, `--ai-note` single-frame fallback, contact-sheet invocation, `--mode video` backwards compatibility, and update `README.md`.

## 7. Acceptance Criteria & Verification

- [x] `uv run pytest -v` passes all existing RFC-0001 tests plus new tests for short-clip fast path, contact-sheet generation, and `--mode` switching.
- [x] Running `one-sec select` on a day with 1 clip `<= 2.0s` (without `--ai-note`) succeeds with **zero** Gemini API calls and works even without `GEMINI_API_KEY` set.
- [x] Running `one-sec select` on a longer clip (`> 2.0s`) or multi-clip day in default `auto` mode sends inline JPEG contact sheet(s) without calling `client.files.upload`.
- [x] Running `one-sec select --mode video` preserves the original RFC-0001 raw video upload path.

## 8. Open Questions

*(All resolved prior to approval.)*

- [x] **Contact-sheet grid size**: Adaptive — `3x3` (9 frames) for clips `<= 20s`, and `4x4` (16 frames) for clips `> 20s`.

## 9. Implementation Notes

- **Key files modified/added**:
  - `src/one_sec/media.py` — Added `compute_contact_sheet_layout`, `generate_contact_sheet` (adaptive `3x3` for `<= 20s`, `4x4` for `> 20s`, interval `>= 1.0s`, auto-rotation, burned `XX.Xs` timestamps, ~1280px compact JPEG), and `extract_keyframe`.
  - `src/one_sec/manifest.py` — Added `"auto"` to `VALID_SOURCES` (v1 schema backwards-compatible).
  - `src/one_sec/config.py`, `.env.example`, `src/one_sec/cli.py` — Added `--mode {auto,contact-sheet,video}`, `--short-threshold`, and `ONE_SEC_SHORT_THRESHOLD_SEC`.
  - `src/one_sec/selector.py` — Implemented Tier 1 zero-token fast path (with lazy `GEMINI_API_KEY` check), single-keyframe `--ai-note` path for short clips, Tier 2 inline JPEG contact-sheet selection (no `files.upload`), and preserved `--mode video`.
  - `tests/test_media.py`, `tests/test_selector.py`, `tests/test_manifest.py`, `README.md` — Expanded test suite to 32 tests and updated CLI docs.
- **Verification**: `uv run pytest -v` (32 passed) + independent standalone checks for zero-token fast path without `GEMINI_API_KEY` and `25s` portrait `4x4` contact-sheet JPEG generation.
