#!/usr/bin/env bash
set -euo pipefail

# Scan tracked files for infrastructure patterns supplied out of band.
#
# Patterns come from the FORBIDDEN_PATTERNS environment variable, fed by a
# GitHub Actions repository variable. They are deliberately not stored in this
# repository. Each non-empty line is one fixed string, matched case-insensitively.
# The variable value is never printed, so CI logs cannot leak it.

if [ -z "${FORBIDDEN_PATTERNS:-}" ]; then
  echo "Forbidden-pattern check: skipping (FORBIDDEN_PATTERNS is empty)."
  exit 0
fi

matched=0
usable=0

while IFS= read -r raw_line || [ -n "$raw_line" ]; do
  line=${raw_line%$'\r'}
  # Trim leading and trailing whitespace.
  line="${line#"${line%%[![:space:]]*}"}"
  line="${line%"${line##*[![:space:]]}"}"

  case "$line" in
    '' | '#'*) continue ;;
  esac

  usable=1
  status=0
  output=$(git grep -n -F -i -e "$line" -- .) || status=$?

  if [ "$status" -eq 0 ]; then
    printf '%s\n' "$output"
    matched=1
  elif [ "$status" -ne 1 ]; then
    echo "Forbidden-pattern check: git grep failed (exit $status)." >&2
    exit 2
  fi
done <<<"$FORBIDDEN_PATTERNS"

if [ "$usable" -eq 0 ]; then
  echo "Forbidden-pattern check: skipping (FORBIDDEN_PATTERNS has no usable line)."
  exit 0
fi

if [ "$matched" -ne 0 ]; then
  echo "Forbidden-pattern check failed: tracked files match a forbidden infrastructure pattern." >&2
  exit 1
fi

echo "Forbidden-pattern check passed: no tracked file matches a forbidden infrastructure pattern."
exit 0
