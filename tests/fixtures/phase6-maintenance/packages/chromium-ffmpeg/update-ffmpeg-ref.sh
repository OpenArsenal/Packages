#!/usr/bin/env bash
set -euo pipefail

# Keep --latest recipe-local and explicit PKGBUILD paths caller-relative.
if [[ "${1:-}" == --latest ]]; then
  (( $# == 1 )) || { echo 'usage: updater --latest' >&2; exit 2; }
  here="$(cd -- "$(dirname -- "$0")" && pwd -P)"
  exec python3 "$here/../../.mise/scripts/codec-sync.py" "$here"
fi

here="$(cd -- "$(dirname -- "$0")" && pwd -P)"
exec bash "$here/../../.mise/scripts/codec-ref.sh" "$@"
