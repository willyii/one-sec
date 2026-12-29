#!/usr/bin/env bash
set -euo pipefail

# Run from the repository root regardless of where this script is invoked.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# End-to-end routine:
#   1. Sync new clips from iCloud Drive/one-sec/inbox/ into media/inbox/
#   2. Scan & deduplicate into manifest.json (importing any <stem>.txt captions)
#   3. AI-select the best highlight clip for each unselected day
#   4. Render & deliver monthly (YYYY-MM.mp4) and yearly/YTD (YYYY.mp4) reels to iCloud Drive/one-sec/reels/
#
# Tip: Customize adaptive bounds in .env (ONE_SEC_MIN_DURATION / ONE_SEC_MAX_DURATION),
# or pass extra flags directly, e.g.:
#   ./run.sh --ai-note
#   ./run.sh --min-duration 1.5 --max-duration 3.0 --mode video
exec uv run one-sec build --sync --deliver --adaptive "$@"
