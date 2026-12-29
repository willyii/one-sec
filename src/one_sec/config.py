"""Environment loading and runtime configuration defaults."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_MANIFEST_PATH = Path("manifest.json")
DEFAULT_OUTPUT_PATH = Path("output/reel.mp4")
DEFAULT_CACHE_DIR = Path(".one-sec-cache")
DEFAULT_SELECT_MODE = "auto"
VALID_SELECT_MODES: tuple[str, ...] = ("auto", "contact-sheet", "video")
DEFAULT_SHORT_THRESHOLD_SEC = 2.0
DEFAULT_WORKERS = 4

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
class Config:
    """Runtime configuration resolved from environment and defaults."""

    gemini_api_key: str | None
    model: str
    font_path: str | None
    cache_dir: Path
    short_threshold_sec: float = DEFAULT_SHORT_THRESHOLD_SEC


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


def resolve_short_threshold(override: float | None = None) -> float:
    """Resolve short-clip fast-path threshold (seconds) from CLI override or env."""
    if override is not None:
        if override < 0:
            raise ValueError(
                f"short_threshold must be >= 0, got {override}."
            )
        return float(override)

    raw_env = os.environ.get("ONE_SEC_SHORT_THRESHOLD_SEC")
    if raw_env:
        try:
            parsed = float(raw_env.strip())
            if parsed >= 0:
                return parsed
            logger.warning(
                "ONE_SEC_SHORT_THRESHOLD_SEC must be >= 0 (got %r); using default %.1fs.",
                raw_env,
                DEFAULT_SHORT_THRESHOLD_SEC,
            )
        except ValueError:
            logger.warning(
                "Invalid ONE_SEC_SHORT_THRESHOLD_SEC (%r); using default %.1fs.",
                raw_env,
                DEFAULT_SHORT_THRESHOLD_SEC,
            )

    return DEFAULT_SHORT_THRESHOLD_SEC


def load_config(
    *,
    model_override: str | None = None,
    font_override: str | None = None,
    cache_dir_override: Path | str | None = None,
    short_threshold_override: float | None = None,
    dotenv_path: Path | None = None,
) -> Config:
    """Load `.env` (if present) and construct runtime configuration."""
    load_dotenv(dotenv_path=dotenv_path, override=False)

    api_key = os.environ.get("GEMINI_API_KEY") or None
    model = model_override or os.environ.get("ONE_SEC_MODEL") or DEFAULT_MODEL
    font_path = resolve_font_path(override=font_override)
    short_threshold_sec = resolve_short_threshold(override=short_threshold_override)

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
    )
