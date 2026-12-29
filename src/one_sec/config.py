"""Environment loading and runtime configuration defaults."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_MANIFEST_PATH = Path("manifest.json")
DEFAULT_OUTPUT_PATH = Path("output/reel.mp4")
DEFAULT_CACHE_DIR = Path(".one-sec-cache")
DEFAULT_SELECT_MODE = "auto"
VALID_SELECT_MODES: tuple[str, ...] = ("auto", "contact-sheet", "video")
DEFAULT_SHORT_THRESHOLD_SEC = 2.0
DEFAULT_CLIP_DURATION_SEC = 1.0
DEFAULT_MIN_DURATION_SEC = 1.5
DEFAULT_MAX_DURATION_SEC = 3.0
MIN_ALLOWED_DURATION_SEC = 0.5
MAX_ALLOWED_DURATION_SEC = 5.0
DEFAULT_WORKERS = 4
DEFAULT_SYNC_SOURCE = "icloud-drive"
VALID_SYNC_SOURCES: tuple[str, ...] = ("icloud-drive", "folder")
DEFAULT_ICLOUD_SYNC_DIR = Path(
    "~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/inbox"
)
DEFAULT_ICLOUD_REELS_DIR = Path(
    "~/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels"
)
DEFAULT_INBOX_DIR = Path("media/inbox")

# Ordered font fallback chain favoring CJK + Latin coverage on macOS,
# with cross-platform fallbacks for Linux and Windows.
SYSTEM_FONT_CANDIDATES: tuple[str, ...] = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/arial.ttf",
)


@dataclass(frozen=True)
class DurationPolicy:
    """Per-clip duration policy (fixed or AI-adaptive)."""

    mode: Literal["fixed", "adaptive"] = "fixed"
    clip_duration_sec: float = DEFAULT_CLIP_DURATION_SEC
    min_duration_sec: float = DEFAULT_MIN_DURATION_SEC
    max_duration_sec: float = DEFAULT_MAX_DURATION_SEC

    def __post_init__(self) -> None:
        if self.mode not in ("fixed", "adaptive"):
            raise ValueError(
                f"DurationPolicy.mode must be 'fixed' or 'adaptive', got {self.mode!r}."
            )
        if not (MIN_ALLOWED_DURATION_SEC <= self.clip_duration_sec <= MAX_ALLOWED_DURATION_SEC):
            raise ValueError(
                f"clip_duration_sec must be between {MIN_ALLOWED_DURATION_SEC} and "
                f"{MAX_ALLOWED_DURATION_SEC}, got {self.clip_duration_sec}."
            )
        if not (MIN_ALLOWED_DURATION_SEC <= self.min_duration_sec <= MAX_ALLOWED_DURATION_SEC):
            raise ValueError(
                f"min_duration_sec must be between {MIN_ALLOWED_DURATION_SEC} and "
                f"{MAX_ALLOWED_DURATION_SEC}, got {self.min_duration_sec}."
            )
        if not (MIN_ALLOWED_DURATION_SEC <= self.max_duration_sec <= MAX_ALLOWED_DURATION_SEC):
            raise ValueError(
                f"max_duration_sec must be between {MIN_ALLOWED_DURATION_SEC} and "
                f"{MAX_ALLOWED_DURATION_SEC}, got {self.max_duration_sec}."
            )
        if self.min_duration_sec > self.max_duration_sec:
            raise ValueError(
                f"min_duration_sec ({self.min_duration_sec}) must be <= "
                f"max_duration_sec ({self.max_duration_sec})."
            )
        if self.mode == "adaptive" and self.min_duration_sec == self.max_duration_sec:
            object.__setattr__(self, "mode", "fixed")
            object.__setattr__(self, "clip_duration_sec", float(self.min_duration_sec))


@dataclass(frozen=True)
class Config:
    """Runtime configuration resolved from environment and defaults."""

    gemini_api_key: str | None
    model: str
    font_path: str | None
    cache_dir: Path
    short_threshold_sec: float | None = None
    duration_policy: DurationPolicy = DurationPolicy()


def effective_short_threshold(
    policy: DurationPolicy,
    explicit_threshold: float | None = None,
) -> float:
    """Return explicit short threshold or derive dynamic default from duration policy."""
    if explicit_threshold is not None:
        if explicit_threshold < 0:
            raise ValueError(
                f"short_threshold must be >= 0, got {explicit_threshold}."
            )
        return float(explicit_threshold)
    target_upper = (
        policy.max_duration_sec if policy.mode == "adaptive" else policy.clip_duration_sec
    )
    return max(DEFAULT_SHORT_THRESHOLD_SEC, target_upper + 1.0)


def _parse_env_float(var_name: str, default: float) -> float:
    raw_env = os.environ.get(var_name)
    if raw_env and raw_env.strip():
        try:
            return float(raw_env.strip())
        except ValueError:
            logger.warning(
                "Invalid %s (%r); using default %.1fs.",
                var_name,
                raw_env,
                default,
            )
    return default


def resolve_duration_policy(
    *,
    adaptive: bool = False,
    clip_duration_override: float | None = None,
    min_duration_override: float | None = None,
    max_duration_override: float | None = None,
) -> DurationPolicy:
    """Resolve and validate DurationPolicy from CLI overrides and environment."""
    if adaptive and clip_duration_override is not None:
        raise ValueError(
            "Cannot combine --clip-duration with --adaptive. "
            "Use --clip-duration for fixed length, or --adaptive with --min-duration/--max-duration."
        )

    clip_duration = (
        float(clip_duration_override)
        if clip_duration_override is not None
        else _parse_env_float("ONE_SEC_CLIP_DURATION", DEFAULT_CLIP_DURATION_SEC)
    )
    min_duration = (
        float(min_duration_override)
        if min_duration_override is not None
        else _parse_env_float("ONE_SEC_MIN_DURATION", DEFAULT_MIN_DURATION_SEC)
    )
    max_duration = (
        float(max_duration_override)
        if max_duration_override is not None
        else _parse_env_float("ONE_SEC_MAX_DURATION", DEFAULT_MAX_DURATION_SEC)
    )

    return DurationPolicy(
        mode="adaptive" if adaptive else "fixed",
        clip_duration_sec=clip_duration,
        min_duration_sec=min_duration,
        max_duration_sec=max_duration,
    )


def resolve_font_path(override: str | None = None) -> str | None:
    """Resolve overlay font path with CLI/env override and graceful fallback."""
    explicit = override or os.environ.get("ONE_SEC_FONT") or None
    if explicit:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return str(explicit_path)
        logger.warning(
            "Configured font path does not exist (%s); falling back to system fonts.",
            explicit,
        )

    for candidate in SYSTEM_FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate

    logger.warning(
        "No known system font found; FFmpeg drawtext will use its default font."
    )
    return None


def resolve_short_threshold(override: float | None = None) -> float | None:
    """Resolve explicit short-clip fast-path threshold (seconds), or None if unset."""
    if override is not None:
        if override < 0:
            raise ValueError(
                f"short_threshold must be >= 0, got {override}."
            )
        return float(override)

    raw_env = os.environ.get("ONE_SEC_SHORT_THRESHOLD_SEC")
    if raw_env and raw_env.strip():
        try:
            parsed = float(raw_env.strip())
            if parsed >= 0:
                return parsed
            logger.warning(
                "ONE_SEC_SHORT_THRESHOLD_SEC must be >= 0 (got %r); using dynamic default.",
                raw_env,
            )
        except ValueError:
            logger.warning(
                "Invalid ONE_SEC_SHORT_THRESHOLD_SEC (%r); using dynamic default.",
                raw_env,
            )

    return None


def resolve_sync_source(override: str | None = None) -> str:
    """Resolve and validate the ingestion source adapter name."""
    raw = override if override is not None else os.environ.get("ONE_SEC_SYNC_SOURCE")
    source = raw.strip() if raw and raw.strip() else DEFAULT_SYNC_SOURCE
    if source not in VALID_SYNC_SOURCES:
        raise ValueError(
            f"Invalid sync source {source!r}; expected one of {VALID_SYNC_SOURCES}."
        )
    return source


def resolve_sync_dir(source: str, override: Path | str | None = None) -> Path:
    """Resolve the upstream sync directory, expanding `~` cleanly."""
    if override is not None:
        return Path(override).expanduser()
    raw_env = os.environ.get("ONE_SEC_SYNC_DIR")
    if raw_env and raw_env.strip():
        return Path(raw_env.strip()).expanduser()
    if source == "icloud-drive":
        return DEFAULT_ICLOUD_SYNC_DIR.expanduser()
    raise ValueError(
        f"Sync source {source!r} requires --from-dir or ONE_SEC_SYNC_DIR to be set."
    )


def resolve_inbox_dir(override: Path | str | None = None) -> Path:
    """Resolve the local staging inbox directory, expanding `~` cleanly."""
    if override is not None:
        return Path(override).expanduser()
    raw_env = os.environ.get("ONE_SEC_INBOX_DIR")
    if raw_env and raw_env.strip():
        return Path(raw_env.strip()).expanduser()
    return DEFAULT_INBOX_DIR.expanduser()


def resolve_reels_dir(override: Path | str | None = None) -> Path:
    """Resolve the mobile reel delivery directory, expanding `~` cleanly."""
    if override is not None:
        return Path(override).expanduser()
    raw_env = os.environ.get("ONE_SEC_REELS_DIR")
    if raw_env and raw_env.strip():
        return Path(raw_env.strip()).expanduser()
    return DEFAULT_ICLOUD_REELS_DIR.expanduser()


def load_config(
    *,
    model_override: str | None = None,
    font_override: str | None = None,
    cache_dir_override: Path | str | None = None,
    short_threshold_override: float | None = None,
    adaptive: bool = False,
    clip_duration_override: float | None = None,
    min_duration_override: float | None = None,
    max_duration_override: float | None = None,
    dotenv_path: Path | None = None,
) -> Config:
    """Load `.env` (if present) and construct runtime configuration."""
    load_dotenv(dotenv_path=dotenv_path, override=False)

    api_key = os.environ.get("GEMINI_API_KEY") or None
    model = model_override or os.environ.get("ONE_SEC_MODEL") or DEFAULT_MODEL
    font_path = resolve_font_path(override=font_override)
    short_threshold_sec = resolve_short_threshold(override=short_threshold_override)
    duration_policy = resolve_duration_policy(
        adaptive=adaptive,
        clip_duration_override=clip_duration_override,
        min_duration_override=min_duration_override,
        max_duration_override=max_duration_override,
    )

    if cache_dir_override is not None:
        cache_dir = Path(cache_dir_override)
    else:
        env_cache = os.environ.get("ONE_SEC_CACHE_DIR")
        cache_dir = Path(env_cache) if env_cache else DEFAULT_CACHE_DIR

    return Config(
        gemini_api_key=api_key,
        model=model,
        font_path=font_path,
        cache_dir=cache_dir,
        short_threshold_sec=short_threshold_sec,
        duration_policy=duration_policy,
    )
