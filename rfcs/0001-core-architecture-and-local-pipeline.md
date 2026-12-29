# RFC-0001: Core Architecture & Local 1-Second Pipeline

- **Status**: Implemented
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: None
- **Supersedes / Superseded by**: None

## 1. Summary

This RFC defines the v0.1 product shape and technical architecture for `one-sec`: a local-first, manifest-driven Python CLI that turns a folder of raw daily videos into a continuous 16:9 "1 second everyday" compilation. An AI-in-the-loop selector (powered by Gemini multimodal video understanding) automatically picks the most representative clip and best 1-second window for each day, while keeping every decision editable in a human-readable `manifest.json` without touching raw footage.

## 2. Problem & Goals

Existing "1 second everyday" apps either lock basic features behind subscriptions, trap personal videos in proprietary formats, or require tedious daily manual scrubbing. `one-sec` aims to make daily presence effortless while keeping 100% of raw footage and metadata user-owned.

- **Zero-friction AI selection**: Automatically choose the best clip (when multiple videos exist for a day) and the most expressive 1-second window using Gemini.
- **Non-destructive, human-overridable state**: Store all scan results, timestamps, and optional notes in a readable `manifest.json` so any day can be manually adjusted and re-rendered.
- **Cinematic 16:9 output**: Normalize mixed phone orientations (portrait and landscape) into a clean `1920x1080` 16:9 reel with date stamps, optional notes, and smooth ambient audio.
- **Clean foundation for cloud ingestion**: Decouple the local pipeline from upstream sources so Google Drive sync can be added cleanly in a follow-up RFC (`RFC-0002`).

## 3. Non-Goals

- **Google Drive / cloud folder syncing** (deferred to `RFC-0002`).
- **Mobile app, PWA, or local Web UI** (deferred to future RFCs).
- **Daily push notifications or habit reminders** (user starts with a self-driven 1-month challenge).
- **Background music (BGM) mixing or beat-synced transitions** (deferred to a future RFC).
- **Video hosting, sharing, or multi-user accounts**.

## 4. Proposed Design

### Tech Stack & Project Layout

- **Language & Packaging**: Python 3.11+ managed via `pyproject.toml` (installable as CLI `one-sec`).
- **Media Engine**: `ffmpeg` and `ffprobe` invoked via Python `subprocess` (no heavy Python video-editing wrappers).
- **AI Provider**: Google Gemini API via the official `google-genai` Python SDK (`GEMINI_API_KEY` in `.env`, default model configurable via `ONE_SEC_MODEL`, e.g., `gemini-2.5-flash`).

```text
one-sec/
├── pyproject.toml
├── src/one_sec/
│   ├── __init__.py
│   ├── cli.py          # CLI entrypoints: scan, select, render, build
│   ├── config.py       # Env loading & runtime defaults
│   ├── manifest.py     # Schema, load/save, atomic writes, lock handling
│   ├── media.py        # ffprobe metadata inspection & date extraction
│   ├── scanner.py      # Directory discovery, hashing, grouping by date
│   ├── selector.py     # Gemini AI-in-the-loop clip & 1s window selector
│   └── renderer.py     # FFmpeg 16:9 normalization, overlay, audio & concat
└── tests/
    ├── test_manifest.py
    ├── test_scanner.py
    ├── test_selector.py
    └── test_renderer.py
```

### Core Abstractions & Manifest Schema

All state lives in a single JSON file (default: `<workspace>/manifest.json`). Raw videos are never modified or moved.

```json
{
  "version": 1,
  "inbox_dir": "./media/inbox",
  "days": {
    "2026-12-28": {
      "date": "2026-12-28",
      "candidates": [
        {
          "path": "2026-12-28/IMG_1042.MOV",
          "sha256": "a1b2c3...",
          "duration_sec": 6.42,
          "width": 1080,
          "height": 1920,
          "has_audio": true,
          "captured_at": "2026-12-28T18:14:02-08:00"
        }
      ],
      "selected": {
        "path": "2026-12-28/IMG_1042.MOV",
        "start_sec": 2.3,
        "duration_sec": 1.0,
        "overlay_position": "bottom_left",
        "source": "ai",
        "ai_reason": "Warm sunset light with clear motion and steady framing."
      },
      "note": null,
      "locked": false
    }
  }
}
```

Key invariants:
- Setting `"locked": true` (or manually editing `selected` and changing `"source": "manual"`) protects a day from being overwritten by subsequent `one-sec select` runs unless `--force` is passed.
- `note` defaults to `null`. Users can write any short text directly in `manifest.json`, or pass `--ai-note` during `select` to let Gemini draft a concise one-line caption (still editable or removable later).

### CLI Commands & Data Flow

1. **`one-sec scan <inbox_dir> [--manifest manifest.json]`**
   - Recursively discovers supported video files (`.mp4`, `.mov`, `.m4v`, `.mkv`).
   - Probes each file with `ffprobe` for duration, resolution, rotation, audio stream presence, and creation timestamp.
   - Determines each clip's calendar date using priority: (1) container `creation_time` metadata (converted to local timezone), (2) `YYYY-MM-DD` pattern in filename/parent folder, (3) file modification time (`mtime`).
   - Deduplicates identical files by `sha256` and merges new candidates into `manifest.json` without clobbering existing selections or notes.

2. **`one-sec select [--manifest manifest.json] [--date YYYY-MM-DD] [--ai-note] [--force]`**
   - Iterates over days that have candidates and either no `selected` entry (or `--force` without `locked: true`).
   - Uploads the day's candidate video(s) to Gemini (cleaning up temporary uploaded files after inference) and requests structured JSON output:
     - `selected_index`: which candidate clip best represents the day (when multiple exist).
     - `start_sec`: start timestamp in seconds for the best 1.0-second highlight.
     - `overlay_position`: one of `"bottom_left"`, `"bottom_right"`, `"top_left"`, `"top_right"` chosen to avoid covering faces, primary subjects, or key visual content during that 1-second window (defaults to `"bottom_left"` if unspecified).
     - `reason`: brief explanation stored in `ai_reason`.
     - `note` (only populated when `--ai-note` is enabled): concise caption (<= 60 chars).
   - Validates and clamps `start_sec` to `[0, max(0, duration_sec - 1.0)]` before saving to `manifest.json`.

3. **`one-sec render [--manifest manifest.json] [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--out output/reel.mp4]`**
   - Filters selected days in chronological order within the optional date range.
   - Renders each day's 1-second clip to a normalized intermediate segment (cached by content hash + selection parameters so unchanged days skip re-encoding):
     - **Video**: `1920x1080` (16:9), `30 fps`, H.264 (`yuv420p`). Non-16:9 clips (such as vertical 9:16 phone footage) are scaled to fit height and centered over a Gaussian-blurred, darkened version of the same frame.
     - **Overlay**: Minimal date stamp (`YYYY.MM.DD`) placed at the clip's `overlay_position` corner (`bottom_left`, `bottom_right`, `top_left`, or `top_right`, with safe padding) so it never obscures important visual content; if `note` is non-empty, renders it subtly beside or directly above/below the date stamp. Uses a macOS system font fallback chain (supporting CJK + Latin, e.g., PingFang / Hiragino / Helvetica Neue, with cross-platform fallback and optional `--font` / `ONE_SEC_FONT` override).
     - **Audio**: Preserves original ambient audio normalized to consistent loudness (e.g., `loudnorm`) with `30ms` fade-in and fade-out to prevent click artifacts between cuts. If a clip has no audio stream, generates 1.0s of silence (`anullsrc`, 48kHz stereo) so concatenation never fails.
   - Concatenates all normalized segments into the final `.mp4` file.

4. **`one-sec build <inbox_dir> [--ai-note] [--out output/reel.mp4]`**
   - Convenience wrapper that executes `scan` → `select` → `render` in sequence.

### Edge Cases & Failure Modes

- **Clip shorter than 1.0 second**: Use the full clip duration (`start_sec = 0.0`, `duration_sec = actual_duration`) and log a warning rather than failing.
- **Silent video (no audio track)**: Automatically synthesize a matching silent stereo track during segment rendering.
- **Rotated phone footage**: Respect FFmpeg auto-rotation metadata before measuring aspect ratio and applying the 16:9 blurred-background filter.
- **Gemini API error, invalid JSON, or quota failure**: Leave that day unselected, record the error in CLI output, persist all previously completed days atomically, and allow safe re-run without re-processing already selected days.
- **Missing or moved source file at render time**: Fail fast with a clear message identifying the date and missing path.

## 5. Alternatives & Trade-offs

| Option | Pros | Cons | Decision |
| :--- | :--- | :--- | :--- |
| **Python + FFmpeg + Gemini + Manifest** | Minimal code, native video understanding in Gemini, non-destructive edits, easy to test | Requires local `ffmpeg` installation | **Chosen** |
| **Go + FFmpeg + Gemini** | Single binary, matches `nano-harness` | More boilerplate for rapid media/JSON prototyping | Rejected (for v0.1) |
| **Pure auto-trim without manifest** | Fewer moving parts | Impossible to tweak a bad AI cut or add notes without re-running | Rejected |
| **Direct Google Drive ingestion in v0.1** | Saves manual transfer immediately | Couples OAuth/sync bugs with core video & AI pipeline | Deferred to `RFC-0002` |

## 6. Implementation Plan

1. **Project Bootstrap & Manifest Layer**: Set up `pyproject.toml`, CLI skeleton (`one-sec`), config loader, and `manifest.py` with schema validation and atomic persistence.
2. **Media Probe & Local Scanner**: Implement `media.py` (`ffprobe` wrapper + date extraction) and `scanner.py` (`one-sec scan`) with unit tests using synthetic FFmpeg test clips.
3. **AI-in-the-Loop Selector**: Implement `selector.py` (`one-sec select`) using `google-genai` structured output, multi-clip day selection, timestamp clamping, `--ai-note`, and unit tests with a mocked Gemini client.
4. **16:9 FFmpeg Renderer & Build Pipeline**: Implement `renderer.py` (`one-sec render` and `one-sec build`) with portrait blurred-background fill, date/note overlay, audio normalization + micro-fades, segment caching, and end-to-end tests.

## 7. Acceptance Criteria & Verification

- [x] `pytest` passes all unit and integration tests (scanner, manifest lock/override behavior, mocked Gemini selector, and FFmpeg renderer on synthetic portrait + landscape + silent clips).
- [x] `one-sec scan <dir>` accurately groups multi-day, multi-clip test folders by date and deduplicates identical files without overwriting locked/manual entries.
- [x] `one-sec select` selects 1 clip and a valid 1.0s timestamp per day via Gemini, respects `locked: true`, and only generates notes when `--ai-note` is passed.
- [x] `one-sec render` produces a playable `1920x1080` 30fps `.mp4` with blurred background fill for vertical clips, visible date stamp, optional note overlay, and click-free ambient audio (including when mixing silent and audio clips).
- [x] End-to-end `one-sec build` succeeds on a real local sample folder of at least 3 days (including one day with 2+ clips and one portrait clip).

## 8. Open Questions

*(All resolved prior to approval.)*

- [x] **Overlay font**: Default to a macOS system font fallback chain (CJK + Latin) with cross-platform fallback and optional `--font` / `ONE_SEC_FONT` override.
- [x] **Overlay placement**: Let Gemini select a per-clip `overlay_position` corner (`bottom_left`, `bottom_right`, `top_left`, `top_right`) so overlays avoid covering important visual content, overridable in `manifest.json`.

## 9. Implementation Notes

- **Key files added**:
  - `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`
  - `src/one_sec/config.py` — `.env` loading, runtime defaults, and macOS/cross-platform CJK+Latin font fallback chain (`ONE_SEC_FONT` / `--font`).
  - `src/one_sec/manifest.py` — Manifest v1 schema, atomic `mkstemp` + `fsync` + `os.replace` writes, and `locked` / `source: "manual"` protection.
  - `src/one_sec/media.py` & `src/one_sec/scanner.py` — `ffprobe` metadata & rotation-aware dimensions, capture date extraction (`creation_time` → filename/parent `YYYY-MM-DD` → `mtime`), SHA-256 deduplication, and non-destructive merge.
  - `src/one_sec/selector.py` — `google-genai` structured JSON selector with multi-clip day choice, `overlay_position` corner selection, `--ai-note` gating (`<= 60` chars), `start_sec` clamping + `< 1.0s` warning, atomic per-day persistence, and `finally` remote file cleanup (including on polling failure).
  - `src/one_sec/renderer.py` & `src/one_sec/cli.py` — `1920x1080` 30fps `yuv420p` H.264 pipeline with blurred darkened background fill for non-16:9 clips, `textfile`+`expansion=none` 4-corner overlays, `loudnorm` + 30ms micro-fades + `anullsrc` 48kHz stereo silence, segment caching, and `scan`/`select`/`render`/`build` CLI commands.
  - `tests/conftest.py`, `tests/test_manifest.py`, `tests/test_scanner.py`, `tests/test_selector.py`, `tests/test_renderer.py` — 16 automated tests covering all modules and edge cases.
- **Verification**: All 16 `pytest` tests and independent multi-day synthetic CLI smoke tests (`scan`, `render`, `build` + `ffprobe` validation) passed.
- **Follow-up RFC ideas**: `RFC-0002` for automated mobile ingestion (Apple Photos album sync via `osxphotos` and/or Google Drive folder sync).
