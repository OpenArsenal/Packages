#!/usr/bin/env bash
set -euo pipefail
find .mise/lib -type f -name '*.sh' -print0
find .mise/tasks -type f ! -name '*.toml' -exec awk '
  FNR == 1 && /^#!.*bash([[:space:]]|$)/ { printf "%s%c", FILENAME, 0 }
' {} +
printf '%s\0' .mise/scripts/codec-ref.sh "$0"
