"""Gemini AI-in-the-loop clip and 1-second highlight selector."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from one_sec.config import DEFAULT_MODEL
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

logger = logging.getLogger(__name__)

TARGET_CLIP_DURATION_SEC = 1.0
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
        description="Start timestamp in seconds for the best 1.0-second highlight."
    )
    overlay_position: Literal[
        "bottom_left", "bottom_right", "top_left", "top_right"
    ] = Field(
        default="bottom_left",
        description=(
            "Corner for the date/note overlay that avoids covering faces, "
            "primary subjects, or key visual content during the 1-second window."
        ),
    )
    reason: str = Field(
        description="Brief explanation of why this clip and 1-second window were chosen."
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


def _build_prompt(day: DayEntry, *, ai_note: bool) -> str:
    lines = [
        f"You are curating a personal '1 second everyday' video journal for {day.date}.",
        f"There are {len(day.candidates)} candidate video clip(s) attached in order:",
    ]
    for idx, cand in enumerate(day.candidates):
        lines.append(
            f"  - index {idx}: {cand.path} (duration: {cand.duration_sec:.2f}s, "
            f"{cand.width}x{cand.height})"
        )
    lines.extend(
        [
            "",
            "Choose the single best candidate clip (`selected_index`) and the most",
            "expressive, visually clear, and memorable 1.0-second window (`start_sec`).",
            "Also choose `overlay_position` from bottom_left, bottom_right, top_left,",
            "top_right so a small date stamp will NOT cover faces, primary subjects,",
            "or key visual content during that 1-second window.",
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


def _clamp_window(
    candidate: Candidate,
    requested_start: float,
    day_date: str,
) -> tuple[float, float]:
    """Validate and clamp (start_sec, duration_sec) for a candidate clip."""
    if candidate.duration_sec < TARGET_CLIP_DURATION_SEC:
        logger.warning(
            "Day %s clip %s is shorter than 1.0s (%.3fs); using full clip duration.",
            day_date,
            candidate.path,
            candidate.duration_sec,
        )
        return 0.0, round(candidate.duration_sec, 3)

    max_start = max(0.0, candidate.duration_sec - TARGET_CLIP_DURATION_SEC)
    clamped_start = min(max(0.0, float(requested_start)), max_start)
    return round(clamped_start, 3), TARGET_CLIP_DURATION_SEC


def _select_single_day(
    *,
    client: Any,
    model: str,
    day: DayEntry,
    inbox_dir: Path,
    ai_note: bool,
) -> tuple[Selection, str | None]:
    """Upload candidate videos for one day, run Gemini inference, and clean up uploads."""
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

        prompt = _build_prompt(day, ai_note=ai_note)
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
    start_sec, duration_sec = _clamp_window(chosen, parsed.start_sec, day.date)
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

    note: str | None = None
    if ai_note and parsed.note:
        cleaned = " ".join(parsed.note.strip().split())
        if cleaned:
            note = cleaned[:MAX_NOTE_LENGTH]

    return selection, note


def select_days(
    manifest_path: Path,
    *,
    date_filter: str | None = None,
    ai_note: bool = False,
    force: bool = False,
    model: str = DEFAULT_MODEL,
    api_key: str | None = None,
    client: Any | None = None,
) -> SelectResult:
    """Run AI selection across eligible days in `manifest_path`, saving atomically per day."""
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

    if client is None:
        if not api_key:
            raise SelectorError(
                "GEMINI_API_KEY is required for `one-sec select`. "
                "Set it in your environment or .env file."
            )
        client = _create_genai_client(api_key)

    for date_key in eligible_dates:
        day = manifest.days[date_key]
        try:
            selection, note = _select_single_day(
                client=client,
                model=model,
                day=day,
                inbox_dir=inbox_dir,
                ai_note=ai_note,
            )
        except Exception as exc:
            logger.error("Failed to select clip for %s: %s", date_key, exc)
            result.errors.append((date_key, str(exc)))
            continue

        day.selected = selection
        if ai_note and note is not None:
            day.note = note

        # Persist atomically after every completed day so partial failures never lose work.
        save_manifest(manifest, manifest_path)
        result.selected += 1

    return result
