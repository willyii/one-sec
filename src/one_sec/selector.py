"""Gemini AI-in-the-loop clip and highlight selector (RFC-0001 to RFC-0004)."""

from __future__ import annotations

import logging
import math
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from one_sec.config import (
    DEFAULT_CLIP_DURATION_SEC,
    DEFAULT_MODEL,
    DEFAULT_SELECT_MODE,
    DEFAULT_WORKERS,
    VALID_SELECT_MODES,
    DurationPolicy,
    effective_short_threshold,
)
from one_sec.manifest import (
    DEFAULT_OVERLAY_POSITION,
    VALID_OVERLAY_POSITIONS,
    Candidate,
    DayEntry,
    Selection,
    load_manifest,
    resolve_inbox_dir,
    save_manifest,
)
from one_sec.media import extract_keyframe, generate_contact_sheet

logger = logging.getLogger(__name__)

TARGET_CLIP_DURATION_SEC = DEFAULT_CLIP_DURATION_SEC
MAX_NOTE_LENGTH = 60
_FILE_POLL_INTERVAL_SEC = 1.0
_FILE_POLL_TIMEOUT_SEC = 120.0


class SelectorError(RuntimeError):
    """Raised on fatal selector configuration errors (e.g., missing API key)."""


class GeminiSelectionResponse(BaseModel):
    """Structured JSON schema requested from Gemini."""

    selected_index: int = Field(
        description="0-based index of the best candidate clip for the day."
    )
    start_sec: float = Field(
        description="Start timestamp in seconds for the best highlight window."
    )
    duration_sec: float | None = Field(
        default=None,
        description=(
            "Target clip duration in seconds (used in adaptive mode, snapped to 0.5s "
            "increments within [min_duration, max_duration]). Set to null in fixed mode."
        ),
    )
    overlay_position: Literal[
        "bottom_left", "bottom_right", "top_left", "top_right"
    ] = Field(
        default="bottom_left",
        description=(
            "Corner for the date/note overlay that avoids covering faces, "
            "primary subjects, or key visual content during the selected window."
        ),
    )
    reason: str = Field(
        description="Brief explanation of why this clip and highlight window were chosen."
    )
    note: str | None = Field(
        default=None,
        description=(
            "Concise one-line caption (<= 60 characters) describing the moment. "
            "Must be null unless explicitly requested."
        ),
    )


@dataclass
class SelectResult:
    """Summary of a `one-sec select` run."""

    selected: int = 0
    skipped: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)


def _create_genai_client(api_key: str) -> Any:
    from google import genai

    return genai.Client(api_key=api_key)


def _file_state_name(uploaded_file: Any) -> str:
    state = getattr(uploaded_file, "state", None)
    if state is None:
        return "ACTIVE"
    name = getattr(state, "name", None)
    return str(name if name is not None else state).upper()


def _wait_for_file_active(
    client: Any,
    uploaded_file: Any,
    *,
    poll_interval: float = _FILE_POLL_INTERVAL_SEC,
    timeout: float = _FILE_POLL_TIMEOUT_SEC,
) -> Any:
    """Poll Gemini File API until an uploaded video finishes processing."""
    deadline = time.monotonic() + timeout
    current = uploaded_file
    while True:
        state = _file_state_name(current)
        if state in ("ACTIVE", "STATE_UNSPECIFIED", ""):
            return current
        if state == "FAILED":
            raise RuntimeError(
                f"Gemini file processing failed for {getattr(current, 'name', 'unknown')}."
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for Gemini to process {getattr(current, 'name', 'unknown')}."
            )
        time.sleep(poll_interval)
        current = client.files.get(name=current.name)


def _format_seconds(sec: float) -> str:
    if abs(sec - round(sec, 1)) < 1e-9:
        return f"{sec:.1f}s"
    return f"{sec:g}s"


def _build_prompt(
    day: DayEntry,
    *,
    ai_note: bool,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> str:
    """Build prompt for legacy full-video File API selection (`--mode video`)."""
    lines = [
        f"You are curating a personal everyday video journal for {day.date}.",
        f"There are {len(day.candidates)} candidate video clip(s) attached in order:",
    ]
    for idx, cand in enumerate(day.candidates):
        lines.append(
            f"  - index {idx}: {cand.path} (duration: {cand.duration_sec:.2f}s, "
            f"{cand.width}x{cand.height})"
        )
    if duration_policy.mode == "adaptive":
        min_label = _format_seconds(duration_policy.min_duration_sec)
        max_label = _format_seconds(duration_policy.max_duration_sec)
        lines.extend(
            [
                "",
                "Choose the single best candidate clip (`selected_index`), the start",
                "timestamp (`start_sec`), and an adaptive `duration_sec` within",
                f"[{min_label}, {max_label}] in 0.5s increments.",
                f"Use shorter durations (closer to {min_label}) for quieter or static scenes",
                f"and longer durations (up to {max_label}) for lively motion, dialogue, or",
                "action-rich moments.",
                "Also choose `overlay_position` from bottom_left, bottom_right, top_left,",
                "top_right so a small date stamp will NOT cover faces, primary subjects,",
                "or key visual content during that selected window.",
                "Provide a brief `reason` explaining your choice.",
            ]
        )
    else:
        dur_label = _format_seconds(duration_policy.clip_duration_sec)
        lines.extend(
            [
                "",
                "Choose the single best candidate clip (`selected_index`) and the most",
                f"expressive, visually clear, and memorable {dur_label} window (`start_sec`)",
                f"with {dur_label} of sustained good content.",
                "Set `duration_sec` to null.",
                "Also choose `overlay_position` from bottom_left, bottom_right, top_left,",
                "top_right so a small date stamp will NOT cover faces, primary subjects,",
                f"or key visual content during that {dur_label} window.",
                "Provide a brief `reason` explaining your choice.",
            ]
        )
    if ai_note:
        lines.append(
            f"Also write a concise, natural one-line caption in `note` (<= {MAX_NOTE_LENGTH} characters)."
        )
    else:
        lines.append("Set `note` to null.")

    return "\n".join(lines)


def _build_contact_sheet_prompt(
    day: DayEntry,
    *,
    ai_note: bool,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> str:
    """Build prompt for inline JPEG contact-sheet selection."""
    lines = [
        f"You are curating a personal everyday video journal for {day.date}.",
        f"Attached in order are {len(day.candidates)} timestamped contact-sheet image(s), "
        "one per candidate video clip:",
    ]
    for idx, cand in enumerate(day.candidates):
        lines.append(
            f"  - index {idx}: {cand.path} (duration: {cand.duration_sec:.2f}s, "
            f"{cand.width}x{cand.height})"
        )
    if duration_policy.mode == "adaptive":
        min_label = _format_seconds(duration_policy.min_duration_sec)
        max_label = _format_seconds(duration_policy.max_duration_sec)
        lines.extend(
            [
                "",
                "Each tile in a contact sheet has its timestamp in seconds printed in the top-left corner.",
                "Choose the single best candidate clip (`selected_index`), `start_sec`, and",
                f"`duration_sec` within [{min_label}, {max_label}] in 0.5s increments.",
                f"Use coarse scene-tier sizing: static/scenery -> {min_label}, "
                f"active people/motion -> {max_label}.",
                "Inspect the chosen tile and subsequent tile(s) covering "
                "[start_sec, start_sec + duration_sec] for visual continuity and choose",
                "`overlay_position` from bottom_left, bottom_right, top_left, top_right so a",
                "small date stamp will NOT cover faces, primary subjects, or key visual content.",
                "Provide a brief `reason` explaining your choice.",
            ]
        )
    else:
        dur_label = _format_seconds(duration_policy.clip_duration_sec)
        lines.extend(
            [
                "",
                "Each tile in a contact sheet has its timestamp in seconds printed in the top-left corner.",
                "Choose the single best candidate clip (`selected_index`) and set `start_sec` to the",
                f"timestamp of the best {dur_label} highlight based on the printed tile timestamps.",
                f"Inspect the chosen tile and subsequent tile(s) covering [start_sec, start_sec + {dur_label}]",
                "for sustained visual continuity and choose `overlay_position` from bottom_left,",
                "bottom_right, top_left, top_right so a small date stamp will NOT cover faces,",
                f"primary subjects, or key visual content across the full {dur_label} window.",
                "Set `duration_sec` to null.",
                "Provide a brief `reason` explaining your choice.",
            ]
        )
    if ai_note:
        lines.append(
            f"Also write a concise, natural one-line caption in `note` (<= {MAX_NOTE_LENGTH} characters)."
        )
    else:
        lines.append("Set `note` to null.")

    return "\n".join(lines)


def _build_single_frame_note_prompt(
    day: DayEntry,
    candidate: Candidate,
    start_sec: float,
    duration_sec: float = DEFAULT_CLIP_DURATION_SEC,
) -> str:
    """Build prompt for single-frame short-clip `--ai-note` + `overlay_position` inference."""
    return "\n".join(
        [
            f"You are curating a personal everyday video journal for {day.date}.",
            f"Attached is a representative frame from the day's short clip: {candidate.path} "
            f"(duration: {candidate.duration_sec:.2f}s, {candidate.width}x{candidate.height}).",
            "",
            f"Set `selected_index` to 0, `start_sec` to {start_sec:.2f}, and `duration_sec` to {duration_sec:.2f}.",
            "Choose `overlay_position` from bottom_left, bottom_right, top_left, top_right",
            "so a small date stamp will NOT cover faces, primary subjects, or key visual content.",
            "Provide a brief `reason` describing the scene.",
            f"Write a concise, natural one-line caption in `note` (<= {MAX_NOTE_LENGTH} characters).",
        ]
    )


def _parse_response(response: Any) -> GeminiSelectionResponse:
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, GeminiSelectionResponse):
        return parsed
    if isinstance(parsed, dict):
        return GeminiSelectionResponse.model_validate(parsed)

    text = getattr(response, "text", None)
    if not text:
        raise ValueError("Gemini returned an empty response.")
    return GeminiSelectionResponse.model_validate_json(text)


def _resolve_target_duration(
    requested_duration: float | None,
    duration_policy: DurationPolicy,
) -> float:
    """Resolve target duration from policy and AI response (with 0.5s adaptive snapping)."""
    if duration_policy.mode == "fixed":
        return duration_policy.clip_duration_sec

    if requested_duration is None or math.isnan(float(requested_duration)):
        return duration_policy.min_duration_sec

    snapped = round(float(requested_duration) * 2.0) / 2.0
    return min(
        max(snapped, duration_policy.min_duration_sec),
        duration_policy.max_duration_sec,
    )


def _clamp_window(
    candidate: Candidate,
    requested_start: float,
    day_date: str,
    *,
    target_duration: float = DEFAULT_CLIP_DURATION_SEC,
) -> tuple[float, float]:
    """Validate and clamp (start_sec, duration_sec) for a candidate clip."""
    if candidate.duration_sec < target_duration:
        logger.warning(
            "Day %s clip %s is shorter than %s (%.3fs); using full clip duration.",
            day_date,
            candidate.path,
            _format_seconds(target_duration),
            candidate.duration_sec,
        )
        return 0.0, round(candidate.duration_sec, 3)

    max_start = max(0.0, candidate.duration_sec - target_duration)
    clamped_start = min(max(0.0, float(requested_start)), max_start)
    return round(clamped_start, 3), round(target_duration, 3)


def _centered_short_window(
    candidate: Candidate,
    day_date: str,
    *,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> tuple[float, float]:
    """Compute centered (start_sec, duration_sec) for a short single-clip day."""
    clip_dur = candidate.duration_sec
    if duration_policy.mode == "adaptive":
        if clip_dur <= duration_policy.max_duration_sec:
            if clip_dur < duration_policy.min_duration_sec:
                logger.warning(
                    "Day %s clip %s is shorter than %s (%.3fs); using full clip duration.",
                    day_date,
                    candidate.path,
                    _format_seconds(duration_policy.min_duration_sec),
                    clip_dur,
                )
            return 0.0, round(clip_dur, 3)
        start_sec = round((clip_dur - duration_policy.max_duration_sec) / 2.0, 2)
        return start_sec, round(duration_policy.max_duration_sec, 3)

    target = duration_policy.clip_duration_sec
    if clip_dur <= target:
        if clip_dur < target:
            logger.warning(
                "Day %s clip %s is shorter than %s (%.3fs); using full clip duration.",
                day_date,
                candidate.path,
                _format_seconds(target),
                clip_dur,
            )
        return 0.0, round(clip_dur, 3)
    start_sec = round((clip_dur - target) / 2.0, 2)
    return start_sec, round(target, 3)


def _format_threshold(threshold_sec: float) -> str:
    return _format_seconds(threshold_sec)


def _has_note(day: DayEntry) -> bool:
    return bool(day.note and day.note.strip())


def _needs_ai_note(day: DayEntry, *, ai_note: bool) -> bool:
    """Enforce note precedence: Existing/Manual > Imported Sidecar > AI Note."""
    return ai_note and not _has_note(day)


def _is_fast_path_eligible(
    day: DayEntry,
    *,
    mode: str,
    short_threshold: float,
    ai_note: bool,
) -> bool:
    """Return True if `day` qualifies for Tier 1 zero-token auto-centering."""
    return (
        mode == "auto"
        and len(day.candidates) == 1
        and day.candidates[0].duration_sec <= short_threshold
        and not ai_note
    )


def _is_single_frame_note_eligible(
    day: DayEntry,
    *,
    mode: str,
    short_threshold: float,
    ai_note: bool,
) -> bool:
    """Return True if `day` qualifies for single-keyframe inline `--ai-note`."""
    return (
        mode != "video"
        and len(day.candidates) == 1
        and day.candidates[0].duration_sec <= short_threshold
        and ai_note
    )


def _clean_note(raw_note: str | None, *, ai_note: bool) -> str | None:
    if not ai_note or not raw_note:
        return None
    cleaned = " ".join(raw_note.strip().split())
    return cleaned[:MAX_NOTE_LENGTH] if cleaned else None


def _select_fast_path(
    *,
    day: DayEntry,
    short_threshold: float,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> tuple[Selection, str | None]:
    """Tier 1: Zero-token auto-centering for short single-clip days."""
    candidate = day.candidates[0]
    start_sec, duration_sec = _centered_short_window(
        candidate,
        day.date,
        duration_policy=duration_policy,
    )
    threshold_label = _format_threshold(short_threshold)
    selection = Selection(
        path=candidate.path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        overlay_position=DEFAULT_OVERLAY_POSITION,
        source="auto",
        ai_reason=f"Short single clip (<= {threshold_label}); auto-centered without LLM.",
    )
    return selection, None


def _select_single_frame_note(
    *,
    client: Any,
    model: str,
    day: DayEntry,
    inbox_dir: Path,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> tuple[Selection, str | None]:
    """Extract 1 centered keyframe JPEG and send inline to Gemini for note + overlay."""
    from google.genai import types

    candidate = day.candidates[0]
    video_path = inbox_dir / candidate.path
    if not video_path.is_file():
        raise FileNotFoundError(
            f"Candidate file missing for {day.date}: {video_path}"
        )

    start_sec, duration_sec = _centered_short_window(
        candidate,
        day.date,
        duration_policy=duration_policy,
    )
    mid_ts = start_sec + (duration_sec / 2.0)

    with tempfile.TemporaryDirectory(prefix="one_sec_frame_") as tmp_dir:
        frame_path = Path(tmp_dir) / "frame.jpg"
        extract_keyframe(video_path, mid_ts, frame_path)
        frame_part = types.Part.from_bytes(
            data=frame_path.read_bytes(),
            mime_type="image/jpeg",
        )

    prompt = _build_single_frame_note_prompt(day, candidate, start_sec, duration_sec)
    response = client.models.generate_content(
        model=model,
        contents=[frame_part, prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=GeminiSelectionResponse,
        ),
    )

    parsed = _parse_response(response)
    overlay_position = (
        parsed.overlay_position
        if parsed.overlay_position in VALID_OVERLAY_POSITIONS
        else DEFAULT_OVERLAY_POSITION
    )
    reason = parsed.reason.strip() if parsed.reason else None

    selection = Selection(
        path=candidate.path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        overlay_position=overlay_position,
        source="ai",
        ai_reason=reason,
    )
    return selection, _clean_note(parsed.note, ai_note=True)


def _select_contact_sheet(
    *,
    client: Any,
    model: str,
    day: DayEntry,
    inbox_dir: Path,
    ai_note: bool,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> tuple[Selection, str | None]:
    """Tier 2: Generate inline JPEG contact sheets and run Gemini inference."""
    from google.genai import types

    video_paths: list[Path] = []
    for candidate in day.candidates:
        video_path = inbox_dir / candidate.path
        if not video_path.is_file():
            raise FileNotFoundError(
                f"Candidate file missing for {day.date}: {video_path}"
            )
        video_paths.append(video_path)

    image_parts: list[Any] = []
    with tempfile.TemporaryDirectory(prefix="one_sec_sheets_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, (candidate, video_path) in enumerate(zip(day.candidates, video_paths)):
            sheet_path = tmp_root / f"sheet_{idx:02d}.jpg"
            generate_contact_sheet(video_path, candidate.duration_sec, sheet_path)
            image_parts.append(
                types.Part.from_bytes(
                    data=sheet_path.read_bytes(),
                    mime_type="image/jpeg",
                )
            )

    prompt = _build_contact_sheet_prompt(
        day,
        ai_note=ai_note,
        duration_policy=duration_policy,
    )
    response = client.models.generate_content(
        model=model,
        contents=[*image_parts, prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=GeminiSelectionResponse,
        ),
    )

    parsed = _parse_response(response)
    if parsed.selected_index < 0 or parsed.selected_index >= len(day.candidates):
        raise ValueError(
            f"Gemini returned out-of-range selected_index={parsed.selected_index} "
            f"for {len(day.candidates)} candidate(s)."
        )

    chosen = day.candidates[parsed.selected_index]
    target_duration = _resolve_target_duration(parsed.duration_sec, duration_policy)
    start_sec, duration_sec = _clamp_window(
        chosen,
        parsed.start_sec,
        day.date,
        target_duration=target_duration,
    )
    overlay_position = (
        parsed.overlay_position
        if parsed.overlay_position in VALID_OVERLAY_POSITIONS
        else DEFAULT_OVERLAY_POSITION
    )
    reason = parsed.reason.strip() if parsed.reason else None

    selection = Selection(
        path=chosen.path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        overlay_position=overlay_position,
        source="ai",
        ai_reason=reason,
    )
    return selection, _clean_note(parsed.note, ai_note=ai_note)


def _select_video(
    *,
    client: Any,
    model: str,
    day: DayEntry,
    inbox_dir: Path,
    ai_note: bool,
    duration_policy: DurationPolicy = DurationPolicy(),
) -> tuple[Selection, str | None]:
    """Legacy RFC-0001: Upload full videos via Gemini File API and clean up uploads."""
    from google.genai import types

    video_paths: list[Path] = []
    for candidate in day.candidates:
        video_path = inbox_dir / candidate.path
        if not video_path.is_file():
            raise FileNotFoundError(
                f"Candidate file missing for {day.date}: {video_path}"
            )
        video_paths.append(video_path)

    uploaded_files: list[Any] = []
    try:
        for video_path in video_paths:
            uploaded = client.files.upload(file=str(video_path))
            uploaded_files.append(uploaded)
            uploaded = _wait_for_file_active(client, uploaded)
            uploaded_files[-1] = uploaded

        prompt = _build_prompt(
            day,
            ai_note=ai_note,
            duration_policy=duration_policy,
        )
        contents: list[Any] = [*uploaded_files, prompt]
        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeminiSelectionResponse,
            ),
        )
    finally:
        for uploaded in uploaded_files:
            name = getattr(uploaded, "name", None)
            if not name:
                continue
            try:
                client.files.delete(name=name)
            except Exception as cleanup_exc:  # pragma: no cover - best effort
                logger.warning("Failed to delete uploaded Gemini file %s: %s", name, cleanup_exc)

    parsed = _parse_response(response)
    if parsed.selected_index < 0 or parsed.selected_index >= len(day.candidates):
        raise ValueError(
            f"Gemini returned out-of-range selected_index={parsed.selected_index} "
            f"for {len(day.candidates)} candidate(s)."
        )

    chosen = day.candidates[parsed.selected_index]
    target_duration = _resolve_target_duration(parsed.duration_sec, duration_policy)
    start_sec, duration_sec = _clamp_window(
        chosen,
        parsed.start_sec,
        day.date,
        target_duration=target_duration,
    )
    overlay_position = (
        parsed.overlay_position
        if parsed.overlay_position in VALID_OVERLAY_POSITIONS
        else DEFAULT_OVERLAY_POSITION
    )
    reason = parsed.reason.strip() if parsed.reason else None

    selection = Selection(
        path=chosen.path,
        start_sec=start_sec,
        duration_sec=duration_sec,
        overlay_position=overlay_position,
        source="ai",
        ai_reason=reason,
    )
    return selection, _clean_note(parsed.note, ai_note=ai_note)


def select_days(
    manifest_path: Path,
    *,
    date_filter: str | None = None,
    ai_note: bool = False,
    force: bool = False,
    model: str = DEFAULT_MODEL,
    api_key: str | None = None,
    client: Any | None = None,
    mode: str = DEFAULT_SELECT_MODE,
    short_threshold: float | None = None,
    duration_policy: DurationPolicy | None = None,
    workers: int = DEFAULT_WORKERS,
    on_progress: Callable[[str], None] | None = None,
) -> SelectResult:
    """Run selection across eligible days in `manifest_path`, saving atomically per day."""
    if mode not in VALID_SELECT_MODES:
        raise SelectorError(
            f"Invalid selection mode {mode!r}; expected one of {VALID_SELECT_MODES}."
        )
    policy = duration_policy if duration_policy is not None else DurationPolicy()
    try:
        resolved_threshold = effective_short_threshold(policy, short_threshold)
    except ValueError as exc:
        raise SelectorError(str(exc)) from exc

    manifest = load_manifest(manifest_path)
    inbox_dir = resolve_inbox_dir(manifest, manifest_path)

    if date_filter is not None and date_filter not in manifest.days:
        raise SelectorError(f"Date {date_filter} not found in manifest {manifest_path}.")

    target_dates = (
        [date_filter] if date_filter is not None else sorted(manifest.days.keys())
    )

    eligible_dates: list[str] = []
    result = SelectResult()
    for date_key in target_dates:
        day = manifest.days[date_key]
        if day.can_select(force=force):
            eligible_dates.append(date_key)
        else:
            result.skipped += 1

    if not eligible_dates:
        return result

    needs_gemini = any(
        not _is_fast_path_eligible(
            manifest.days[date_key],
            mode=mode,
            short_threshold=resolved_threshold,
            ai_note=_needs_ai_note(manifest.days[date_key], ai_note=ai_note),
        )
        for date_key in eligible_dates
    )

    if needs_gemini and client is None:
        if not api_key:
            raise SelectorError(
                "GEMINI_API_KEY is required for `one-sec select`. "
                "Set it in your environment or .env file."
            )
        client = _create_genai_client(api_key)

    total_eligible = len(eligible_dates)
    effective_workers = max(1, min(workers, total_eligible))
    manifest_lock = threading.Lock()
    done_count = 0

    def _run_day(date_key: str) -> tuple[str, Selection | None, str | None, str | None]:
        day = manifest.days[date_key]
        needs_ai_note = _needs_ai_note(day, ai_note=ai_note)
        if _is_fast_path_eligible(
            day,
            mode=mode,
            short_threshold=resolved_threshold,
            ai_note=needs_ai_note,
        ):
            mode_label = "fast-path"
        elif _is_single_frame_note_eligible(
            day,
            mode=mode,
            short_threshold=resolved_threshold,
            ai_note=needs_ai_note,
        ):
            mode_label = "keyframe + ai-note"
        elif mode == "video":
            mode_label = f"video upload, {len(day.candidates)} clip(s)"
        else:
            mode_label = f"contact-sheet, {len(day.candidates)} clip(s)"

        if on_progress:
            on_progress(f"  [select] starting {date_key} ({mode_label})...")

        try:
            if _is_fast_path_eligible(
                day,
                mode=mode,
                short_threshold=resolved_threshold,
                ai_note=needs_ai_note,
            ):
                selection, note = _select_fast_path(
                    day=day,
                    short_threshold=resolved_threshold,
                    duration_policy=policy,
                )
            elif _is_single_frame_note_eligible(
                day,
                mode=mode,
                short_threshold=resolved_threshold,
                ai_note=needs_ai_note,
            ):
                selection, note = _select_single_frame_note(
                    client=client,
                    model=model,
                    day=day,
                    inbox_dir=inbox_dir,
                    duration_policy=policy,
                )
            elif mode == "video":
                selection, note = _select_video(
                    client=client,
                    model=model,
                    day=day,
                    inbox_dir=inbox_dir,
                    ai_note=needs_ai_note,
                    duration_policy=policy,
                )
            else:
                selection, note = _select_contact_sheet(
                    client=client,
                    model=model,
                    day=day,
                    inbox_dir=inbox_dir,
                    ai_note=needs_ai_note,
                    duration_policy=policy,
                )
            return date_key, selection, note, None
        except Exception as exc:
            return date_key, None, None, str(exc)

    def _record_outcome(
        date_key: str,
        selection: Selection | None,
        note: str | None,
        err: str | None,
    ) -> None:
        nonlocal done_count
        with manifest_lock:
            done_count += 1
            if err is not None or selection is None:
                logger.error("Failed to select clip for %s: %s", date_key, err)
                result.errors.append((date_key, err or "Unknown selection error"))
                if on_progress:
                    on_progress(
                        f"  [select {done_count}/{total_eligible}] {date_key} FAILED: {err}"
                    )
                return

            day = manifest.days[date_key]
            day.selected = selection
            if _needs_ai_note(day, ai_note=ai_note) and note is not None:
                day.note = note

            # Persist atomically after every completed day so partial failures never lose work.
            save_manifest(manifest, manifest_path)
            result.selected += 1
            if on_progress:
                on_progress(
                    f"  [select {done_count}/{total_eligible}] {date_key} -> "
                    f"{selection.path} @ {selection.start_sec:.2f}s "
                    f"({selection.duration_sec:.2f}s, {selection.overlay_position})"
                )

    if effective_workers == 1:
        for date_key in eligible_dates:
            _record_outcome(*_run_day(date_key))
    else:
        with ThreadPoolExecutor(max_workers=effective_workers) as pool:
            futures = [pool.submit(_run_day, date_key) for date_key in eligible_dates]
            for future in as_completed(futures):
                _record_outcome(*future.result())

    result.errors.sort(key=lambda item: item[0])
    return result
