#!/usr/bin/env bash
set -euo pipefail

# Run from the repository root regardless of where this script is invoked.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

CLEAR_REELS=false
for arg in "$@"; do
  case "$arg" in
    --all)
      CLEAR_REELS=true
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./reset.sh [--all]

Reset local one-sec state, cache, and staged clips so you can rebuild from scratch with ./run.sh.
Your .env file and original videos in iCloud Drive/one-sec/inbox/ are never touched.

Options:
  --all   Also delete previously delivered *.mp4 reels in iCloud Drive/one-sec/reels/
          (or ONE_SEC_REELS_DIR if set in .env / environment).
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (use --help for usage)" >&2
      exit 1
      ;;
  esac
done

rm -rf \
  manifest.json \
  .one-sec-ingest.json \
  .one-sec-deliver.json \
  .one-sec.lock \
  .one-sec-cache \
  media/inbox \
  output

echo "Reset local state, cache, media/inbox, and output/."

if [ "$CLEAR_REELS" = true ]; then
  REELS_DIR="${ONE_SEC_REELS_DIR:-$HOME/Library/Mobile Documents/com~apple~CloudDocs/one-sec/reels}"
  if [ -d "$REELS_DIR" ]; then
    find "$REELS_DIR" -maxdepth 1 -type f -name '*.mp4' -delete
    echo "Cleared delivered *.mp4 reels in: $REELS_DIR"
  fi
fi

echo "Done. Run ./run.sh to sync and rebuild from scratch."
