#!/usr/bin/env bash
# Shared test setup for the Bats suite. No Arch tooling is required.
bats_repo_setup() {
  root="$(cd -- "$BATS_TEST_DIRNAME/../.." && pwd -P)" || return 1
  export MISE_STATE_DIR="$BATS_TEST_TMPDIR/mise-state"
  export MISE_TRUSTED_CONFIG_PATHS="$root"
  set -euo pipefail
}

# Preserve the existing behavior-oriented assertions during migration.
fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}
