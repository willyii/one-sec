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
# Tip: Put persistent defaults like ONE_SEC_CLIP_DURATION=2.0 in .env,
# or pass extra flags directly, e.g.:
#   ./run.sh --clip-duration 2.0 --ai-note
#   ./run.sh --adaptive --min-duration 1.5 --max-duration 3.0
exec uv run one-sec build --sync --deliver "$@"
