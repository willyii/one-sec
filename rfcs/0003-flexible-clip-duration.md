# RFC-0003: Flexible Per-Clip Duration (Hybrid Fixed & Adaptive 1s–3s)

- **Status**: Implemented
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md), [RFC-0002](./0002-token-efficient-selection.md)
- **Supersedes / Superseded by**: None

## 1. Summary

A strict `1.0s` cut works well for year-long recaps, but can feel too abrupt to register what is happening in a monthly personal journal. This RFC adopts a **Hybrid duration model**: a configurable fixed default duration (`--clip-duration`, keeping `1.0s` default for backwards compatibility while recommending `1.5s–2.0s` for monthly reels), paired with an opt-in `--adaptive` mode (`--min-duration` / `--max-duration`, snapped to clean `0.5s` increments) so Gemini can give action-rich moments more breathing room without producing erratic pacing.

## 2. Problem & Goals

- **Let moments breathe**: Allow users to configure longer clip durations (e.g., `1.5s`, `2.0s`, `2.5s`, `3.0s`) without breaking `manifest.json` v1 compatibility or per-day segment caching.
- **Support opt-in AI-adaptive pacing**: Let Gemini vary clip length within `[min_duration, max_duration]` in clean `0.5s` steps (e.g., `1.5s` for static scenery, `2.5s–3.0s` for lively interaction).
- **Keep RFC-0002 fast path smart**: Scale the default zero-token `--short-threshold` dynamically when clip duration increases so short clips don't waste LLM calls.
- **Smooth audio on longer cuts**: Slightly soften audio fade-in/out on clips `>= 1.5s` so ambient sound and speech fragments don't cut harshly, without breaking `-c copy` concatenation.

## 3. Non-Goals

- **Audio crossfades or video dissolve transitions** (would break per-day segment caching and lossless `-c copy` concatenation).
- **Render-time re-trimming** (`one-sec render` remains strictly manifest-driven; changing duration applies on `select` / `build` to unselected days or unlocked days with `--force`).
- **Freeze-frame, slow-motion, or black-padding** when a source video is shorter than the target duration.
- **Bumping `manifest.json` schema version** (v1 `Selection.duration_sec` already supports arbitrary positive floats).

## 4. Proposed Design

### Core Abstractions & CLI Surface

Add a lightweight `DurationPolicy` dataclass in `src/one_sec/config.py`:

```python
@dataclass(frozen=True)
class DurationPolicy:
    mode: Literal["fixed", "adaptive"] = "fixed"
    clip_duration_sec: float = 1.0
    min_duration_sec: float = 1.5
    max_duration_sec: float = 3.0
```

Extend `one-sec select` and `one-sec build` with:
- `--clip-duration <sec>` (env: `ONE_SEC_CLIP_DURATION`, default `1.0`): fixed target clip duration (validated within `[0.5, 5.0]`).
- `--adaptive` (boolean flag, default `False`): enables AI-adaptive per-day duration within `[min_duration, max_duration]`.
- `--min-duration <sec>` (env: `ONE_SEC_MIN_DURATION`, default `1.5`): lower bound in `--adaptive` mode.
- `--max-duration <sec>` (env: `ONE_SEC_MAX_DURATION`, default `3.0`): upper bound in `--adaptive` mode.

Validation rules:
- Reject combining explicit `--clip-duration` with `--adaptive`.
- Enforce `0.5 <= min_duration <= max_duration <= 5.0` (if `min_duration == max_duration`, behave as fixed).
- Keep `one-sec render` unchanged (strictly renders `Selection.duration_sec` from `manifest.json`).

### Behavior & Data Flow

1. **Dynamic `--short-threshold` (`config.py` & `selector.py`)**
   - Distinguish explicit `--short-threshold` / `ONE_SEC_SHORT_THRESHOLD_SEC` from unset (`None`).
   - When unset, derive `effective_short_threshold = max(2.0, target_upper + 1.0)` where `target_upper = clip_duration_sec` (fixed) or `max_duration_sec` (adaptive).
   - Preserves `2.0s` when `clip_duration = 1.0s`, scales to `3.0s` for `2.0s` clips, and still allows `--short-threshold 0` to disable the fast path.

2. **Tier 1 Fast Path (`selector.py`)**
   - **Fixed mode** (`clip_dur <= effective_short_threshold`):
     - If `clip_dur <= clip_duration_sec`: return `(0.0, clip_dur)` and log a warning.
     - Else: center window `start_sec = round((clip_dur - clip_duration_sec) / 2.0, 2)`, `duration_sec = clip_duration_sec`.
   - **Adaptive mode** (`clip_dur <= max_duration_sec + 1.0`):
     - If `clip_dur <= max_duration_sec`: keep full clip `(0.0, clip_dur)` (warn only if `< min_duration_sec`).
     - Else: center `max_duration_sec` window (`start_sec = round((clip_dur - max_duration_sec) / 2.0, 2)`).

3. **Gemini Structured Schema & Prompts (`selector.py`)**
   - Add optional `duration_sec: float | None = Field(default=None, ...)` to `GeminiSelectionResponse`.
   - **Fixed mode**: instruct Gemini to pick `start_sec` with `clip_duration_sec` of sustained good content (in `contact-sheet` mode, inspect the chosen tile and subsequent tile(s) covering `[start_sec, start_sec + clip_duration_sec]` for visual continuity and `overlay_position`); ignore `duration_sec` in output.
   - **Adaptive mode**: instruct Gemini to choose `duration_sec` within `[min_duration, max_duration]` (in `contact-sheet` mode, use coarse scene-tier sizing: static/scenery → `min_duration`, active people/motion → `max_duration`; document that audio/motion-aware pacing is most accurate with `--mode video`).
   - **0.5s Bucket Snapping**: round AI-returned `duration_sec` to the nearest `0.5s` increment, clamp to `[min_duration, max_duration]`, and then clamp `[start_sec, duration_sec]` against `candidate.duration_sec`.

4. **Audio Fade Polish (`renderer.py`)**
   - In `_build_audio_filter`, use `fade = min(0.06, dur * 0.03)` when `dur >= 1.5` (otherwise keep `min(0.03, dur / 4.0)`), giving a smooth `45–60ms` edge fade on 2s–3s clips while keeping segment caching and `-c copy` concat untouched.
   - `_compute_segment_cache_key` already hashes `round(duration_sec, 3)`, so per-day duration edits automatically invalidate only that day's cached segment.

### Edge Cases & Failure Modes

- **Source clip shorter than target duration** (e.g., `1.4s` clip with `--clip-duration 2.0`): clamp to `(0.0, 1.4)` and log a warning; never pad or freeze-frame.
- **Gemini returns `duration_sec = null` or out-of-range in `--adaptive` mode**: fall back to `min_duration` (or clamp to `[min_duration, max_duration]`) after `0.5s` snapping.
- **Tail overrun**: if Gemini returns `start_sec` near the end of a clip so `start_sec + duration_sec > clip_dur`, clamp `start_sec = max(0.0, clip_dur - duration_sec)`.
- **Already-selected days**: changing `--clip-duration` or `--adaptive` never overwrites existing selections unless `--force` is passed, and never overwrites `locked: true`.

## 5. Alternatives & Trade-offs

| Option | Pros | Cons | Decision |
| :--- | :--- | :--- | :--- |
| **Hybrid (Fixed configurable + opt-in `--adaptive` w/ `0.5s` snapping)** | Predictable default rhythm, expressive adaptive option, backwards-compatible `1.0s` default | Slightly more CLI flags & prompt branching | **Chosen** |
| **Fixed configurable only (`--clip-duration`)** | Minimal code and simplest mental model | Cannot give dynamic scenes extra breathing room automatically | Subset of Chosen |
| **Always AI-adaptive (arbitrary floats)** | Maximum flexibility | Jagged pacing without beat-sync; weak signal in `contact-sheet` mode | Rejected |

## 6. Implementation Plan

1. **Config & CLI (`src/one_sec/config.py`, `src/one_sec/cli.py`, `.env.example`)**: Add `DurationPolicy`, `ONE_SEC_CLIP_DURATION` / `ONE_SEC_MIN_DURATION` / `ONE_SEC_MAX_DURATION`, nullable `short_threshold_sec`, CLI flags (`--clip-duration`, `--adaptive`, `--min-duration`, `--max-duration`), and flag validation.
2. **Selector Generalization (`src/one_sec/selector.py`)**: Replace hardcoded `TARGET_CLIP_DURATION_SEC = 1.0` across `_clamp_window`, `_centered_short_window`, `GeminiSelectionResponse`, prompts, progress logs, and dynamic `effective_short_threshold`; add `0.5s` bucket snapping for `--adaptive`.
3. **Renderer Audio Polish & Tests (`src/one_sec/renderer.py`, `tests/`, `README.md`)**: Update `_build_audio_filter` for `>= 1.5s` clips, add unit tests covering fixed `2.0s`, `--adaptive` `0.5s` snapping, short-clip clamping, dynamic `--short-threshold`, and mixed-duration rendering, and update `README.md`.

## 7. Acceptance Criteria & Verification

- [x] `uv run pytest -v` passes all existing tests plus new tests for `--clip-duration`, `--adaptive` (`0.5s` snapping and clamping), dynamic `--short-threshold`, and mixed-duration rendering.
- [x] `one-sec select --clip-duration 2.0` selects `2.0s` windows (clamping clips `< 2.0s` with a warning) and auto-scales the zero-token fast path threshold to `3.0s` when `--short-threshold` is unset.
- [x] `one-sec select --adaptive --min-duration 1.5 --max-duration 3.0` snaps Gemini's chosen duration to `0.5s` increments within `[1.5, 3.0]` and clamps against source duration.
- [x] `one-sec render` seamlessly concatenates a manifest with mixed per-day durations (e.g., `1.0s`, `2.0s`, `2.5s`) into a playable `1920x1080` 30fps `.mp4` whose total duration matches the sum of segment durations.
- [x] Combining `--clip-duration` with `--adaptive` or passing `min > max` fails fast with a clear CLI error.

## 8. Open Questions

*(None — design aligned via Swarm research and user selection of Option C.)*

## 9. Implementation Notes

- **Key files modified / added**:
  - `src/one_sec/config.py`: Added `DurationPolicy` (with `[0.5, 5.0]` bounds, `min <= max` validation, and `min == max` normalization to fixed mode), `resolve_duration_policy` (`ONE_SEC_CLIP_DURATION`, `ONE_SEC_MIN_DURATION`, `ONE_SEC_MAX_DURATION`), nullable `Config.short_threshold_sec`, and `effective_short_threshold`.
  - `src/one_sec/cli.py`: Added `--clip-duration`, `--adaptive`, `--min-duration`, and `--max-duration` to `one-sec select` and `one-sec build` with fail-fast validation; kept `one-sec render` strictly manifest-driven.
  - `src/one_sec/selector.py`: Added `duration_sec: float | None` to `GeminiSelectionResponse`, generalized Tier 1 fast path, single-frame note, contact-sheet, and video selectors/prompts for fixed and adaptive duration policies, and added `0.5s` bucket snapping with `null`/out-of-range/tail-overrun/short-source clamping.
  - `src/one_sec/renderer.py`: Updated `_build_audio_filter` to use `fade = min(0.06, dur * 0.03)` for `dur >= 1.5` (preserving `min(0.03, dur / 4.0)` for `< 1.5`) without changing `-c copy` concat or segment cache keys.
  - `.env.example` & `README.md`: Documented the new environment variables, CLI flags, dynamic `--short-threshold` behavior, and `--mode video` recommendation for adaptive pacing.
  - `tests/test_cli.py`, `tests/test_selector.py`, `tests/test_renderer.py`: Added unit and end-to-end FFmpeg tests covering fixed `2.0s`, adaptive `0.5s` snapping, short-clip/tail clamping, dynamic `--short-threshold`, CLI validation errors, audio fade formulas, and mixed-duration rendering/cache invalidation.
- **Verification**: Full suite `uv run pytest -v` passed (56/56 tests) and CLI error smoke checks passed via independent Swarm verifier.
