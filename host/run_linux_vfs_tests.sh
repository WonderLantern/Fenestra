#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_PATH=""
TMP_BASE=""
OVERWRITE=0

while (($# > 0)); do
  case "$1" in
    --log)
      LOG_PATH="${2:?missing value for --log}"
      shift 2
      ;;
    --tmp-dir)
      TMP_BASE="${2:?missing value for --tmp-dir}"
      shift 2
      ;;
    --overwrite)
      OVERWRITE=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--log PATH] [--tmp-dir DIR] [--overwrite]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -n "$LOG_PATH" && -e "$LOG_PATH" && "$OVERWRITE" -ne 1 ]]; then
  echo "Refusing to overwrite existing log: $LOG_PATH" >&2
  exit 2
fi

if [[ -n "$TMP_BASE" ]]; then
  mkdir -p "$TMP_BASE"
  TD="$(mktemp -d "$TMP_BASE/fx-vfs-XXXXXX")"
else
  TD="$(mktemp -d "${TMPDIR:-/tmp}/fx-vfs-XXXXXX")"
fi
trap 'rm -rf "$TD"' EXIT

HEAD="${FENESTRA_HEAD:-$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)}"
if [[ -n "${FENESTRA_STATUS+x}" ]]; then
  STATUS="${FENESTRA_STATUS:-<clean>}"
elif RAW_STATUS="$(git -C "$REPO_ROOT" status -s 2>/dev/null)"; then
  STATUS="${RAW_STATUS:-<clean>}"
else
  STATUS="<unknown>"
fi

run_suite() {
  echo "HEAD=$HEAD"
  echo "STATUS=$STATUS"
  echo "=== UNSHARE TEST ==="
  (cd "$REPO_ROOT" && unshare --mount --propagation private env \
    FENESTRA_TEST_MOUNTS=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TEMP="$TD" TMP="$TD" TMPDIR="$TD" FENESTRA_TMP_DIR="$TD" \
    python3 -B -m unittest discover -s tests -p test_linux_file_overlay.py -v)
}

if [[ -n "$LOG_PATH" ]]; then
  mkdir -p "$(dirname "$LOG_PATH")"
  set +e
  run_suite >"$LOG_PATH" 2>&1
  RC=$?
  set -e
  echo "VFS_RC=$RC"
  cat "$LOG_PATH"
  exit "$RC"
else
  run_suite
fi
