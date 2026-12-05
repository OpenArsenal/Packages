#!/usr/bin/env bash
# Shared test setup for the Bats suite. No Arch tooling is required.
bats_repo_setup() {
  root="$(cd -- "$BATS_TEST_DIRNAME/../.." && pwd -P)" || return 1
  # These two unchanged cases invoke the Bash file explicitly. Test the new
  # executable against that frozen contract in test_entrypoints.py.
  case "${BATS_TEST_FILENAME##*/}:${BATS_TEST_DESCRIPTION,,}" in
    "file-scans.bats:build log cleanup refuses a partial directory scan") root="$root/tests/fixtures/phase5a-installed" ;;
    'safe-operations.bats:doctor checks jq and timeout before declaring the host ready'|\
    'safe-operations.bats:doctor python mode fails without provisioning or using the active consumer environment')
      root="$root/tests/fixtures/python-entrypoints-bash"
      ;;
  esac
  export MISE_STATE_DIR="$BATS_TEST_TMPDIR/mise-state"
  export MISE_TRUSTED_CONFIG_PATHS="$root"
  set -euo pipefail
}

# Preserve the existing behavior-oriented assertions during migration.
fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

# Extract the signed reference's Bash code only in legacy shell contract cases.
bats_build_reference() {
  local dest="$BATS_TEST_TMPDIR/phase8-reference"
  mkdir -p "$dest"
  tar -xzf "$root/tests/fixtures/phase8-build-chroot/source.tar.gz" -C "$dest"
  printf '%s\n' "$dest"
}

# Shell orchestration tests run even on Ubuntu without an Arch venv. Only the
# disposable toolkit substitutes its interpreter boundary. Never trust a
# consumer-supplied path in a production entrypoint.
bats_task_toolkit() {
  local toolkit="$1"
  mkdir -p "$toolkit/.mise" "$toolkit/.venv/bin"
  cp -a "$root/.mise/lib" "$root/.mise/tasks" "$toolkit/.mise/"
  tar -xzf "$root/tests/fixtures/phase8-build-chroot/source.tar.gz" -C "$toolkit"
  cp "$root/tests/fixtures/planner-producer.bash" "$toolkit/.venv/bin/python"
  chmod +x "$toolkit/.venv/bin/python"
  cat >"$toolkit/.mise/lib/python-env.sh" <<'STUB'
python_root="$(cd -- "${BASH_SOURCE[0]%/*}/../.." && pwd -P)"
python_venv="$python_root/.venv"
python::require() { [[ -x "$python_venv/bin/python" ]]; }
python::clean() { "$@"; }
STUB
}
