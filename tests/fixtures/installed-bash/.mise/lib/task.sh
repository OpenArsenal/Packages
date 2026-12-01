# shellcheck shell=bash

# Locate toolkit code from this file, never from the consumer's data root.
task_lib_dir="${BASH_SOURCE[0]%/*}"

task::bootstrap() {
  set -euo pipefail

  if [[ "${DEBUG:-0}" == "1" ]]; then
    set -x
  fi
}

task::require_env() {
  local name

  for name in "$@"; do
    [[ -n "${!name:-}" ]] || {
      echo "error: $name not set" >&2
      exit 1
    }
  done
}

# Mise serializes variadic values as shell words. Decode them without executing them.
task::read_args() {
  local -n _task_args="$1"
  local _task_fd _task_pid
  local -a _task_values=()
  exec {_task_fd}< <(python3 -c 'import os, shlex, sys
words = shlex.split(sys.argv[1])
sys.stdout.buffer.write(b"".join(os.fsencode(word) + b"\0" for word in words))' "$2" 2>/dev/null) || return 1
  _task_pid=$!
  mapfile -d '' -t _task_values <&"$_task_fd"
  exec {_task_fd}<&-
  if ! wait "$_task_pid"; then
    echo 'error: unable to decode task arguments' >&2
    return 1
  fi
  _task_args=("${_task_values[@]}")
}

task::run_root() {
  if (( EUID == 0 )); then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    echo "error: root privileges required; install sudo" >&2
    return 127
  fi
}

task::has_root_runner() {
  (( EUID == 0 )) || command -v sudo >/dev/null 2>&1
}
