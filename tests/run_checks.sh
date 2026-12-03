#!/usr/bin/env bash
# Run lint, type, and test checks with uv. Writes all output to one log file.
# Usage: bash tests/run_checks.sh
set -uo pipefail

PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$PROJECT/check-logs"
LOG="$LOG_DIR/checks_$(date +%Y%m%d_%H%M%S).log"
PYTHON_VERSION="3.14"
FAILED=()
export NO_COLOR=1

run() {
  local name="$1"
  shift
  local started=$SECONDS
  printf '\n===== %s =====\nstarted: %s\n$ %s\n' "$name" "$(date -Iseconds)" "$*" >>"$LOG"
  "$@" >>"$LOG" 2>&1
  local code=$?
  local took=$((SECONDS - started))
  printf 'exit code: %s (%ss)\n' "$code" "$took" >>"$LOG"
  if [ "$code" -eq 0 ]; then
    printf '%s %-10s PASS (%ss)\n' "$(date +%H:%M:%S)" "$name" "$took"
  else
    printf '%s %-10s FAIL (%s, %ss)\n' "$(date +%H:%M:%S)" "$name" "$code" "$took"
    FAILED+=("$name")
  fi
}

if ! command -v uv >/dev/null 2>&1; then
  echo "uv not found. Install it first: https://docs.astral.sh/uv/getting-started/installation/"
  exit 1
fi

mkdir -p "$LOG_DIR"
cd "$PROJECT"
printf 'stats_backfill checks %s\n' "$(date -Iseconds)" >"$LOG"

run os       uname -a
run release  cat /etc/os-release
run uv       uv --version
run sync     uv sync --python "$PYTHON_VERSION" --extra test
run versions uv run python -c "import sys, importlib.metadata as m; print(sys.version); print('homeassistant', m.version('homeassistant')); print('phcc', m.version('pytest-homeassistant-custom-component'))"
run ruff     uv run ruff check . --output-format concise
run format   uv run ruff format --check .
run mypy     uv run mypy custom_components
run pytest   uv run pytest -q -rfE --color=no --cov=custom_components.stats_backfill --cov-report=term-missing

if [ "${#FAILED[@]}" -eq 0 ]; then
  printf '\n===== SUMMARY %s =====\nAll checks passed.\n' "$(date -Iseconds)" | tee -a "$LOG"
else
  printf '\n===== SUMMARY %s =====\nFailed: %s\n' "$(date -Iseconds)" "${FAILED[*]}" | tee -a "$LOG"
fi
printf 'Log file: %s\n' "$LOG"
[ "${#FAILED[@]}" -eq 0 ]
