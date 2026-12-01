# shellcheck shell=bash
# Compatibility bridge for the remaining Bash planner and checker callers.

python_root="$(cd -- "${BASH_SOURCE[0]%/*}/../.." && pwd -P)"
python_venv="$python_root/.venv"
python_probe="$python_root/.mise/lib/packaging_env.py"

python::clean() {
  env -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT "$@"
}

python::require() {
  # Keep the directory lease open in the calling shell through its last
  # interpreter use. It is the same inode used by the Python setup task.
  exec {python_lease}<"$python_root" || return
  if ! flock -sn "$python_lease"; then
    exec {python_lease}<&-
    echo 'Python environment busy. Finish active toolkit tasks or provisioning before retrying.' >&2
    return 1
  fi
  if ! python::clean /usr/bin/python -IB "$python_probe" require; then
    exec {python_lease}<&-
    return 1
  fi
}
