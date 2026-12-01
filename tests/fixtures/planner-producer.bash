#!/usr/bin/env bash
# Scripted producer for shell-only Ubuntu Bats tests. This never ships as a
# planner. Native tests exercise the real toolkit interpreter and producer.
set -euo pipefail
[[ "$1" == -IB && "$2" == */.mise/scripts/planner_cli.py ]]
shift 2
mode="$1" force="$2"
shift 2
[[ $# == 1 ]] || exit 2
case "$1" in
  demo) package="$PACKAGES_DIR/demo" ;;
  ./demo|*/demo) package="$(cd -- "$1" && pwd -P)" ;;
  *) echo "error: no local package provides: $1" >&2; exit 1 ;;
esac
[[ -f "$package/PKGBUILD" ]]
case "${VERCMP_MODE:-ok}" in
  fail) echo 'error: unable to compare package versions' >&2; exit 2 ;;
  malformed) echo 'error: invalid vercmp result' >&2; exit 2 ;;
esac
if [[ -f "${REPO_DB:-}" ]]; then
  bsdtar -tf "$REPO_DB" >/dev/null
  bsdtar -xOf "$REPO_DB" demo/desc >/dev/null
  if [[ "$force" == false ]]; then
    package=''
  fi
fi
if [[ "$mode" == paths ]]; then
  [[ -z "$package" ]] || printf '%s\0' "$package"
  printf '\0'
elif [[ -n "$package" ]]; then
  printf '%s\t%s\n' "${package##*/}" "$package"
fi
