# shellcheck shell=bash

python_root="$(cd -- "${BASH_SOURCE[0]%/*}/../.." && pwd -P)"
python_venv="$python_root/.venv"
python_probe="$python_root/.mise/scripts/python-ready.py"

python::clean() {
  env -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT "$@"
}

python::fingerprint() {
  python::clean /usr/bin/python -IB "$python_probe" fingerprint
}

python::binding() {
  python::clean "$python_venv/bin/python" -IB "$python_probe" binding
}

python::require() {
  local current
  if [[ ! -L "$python_venv" && -x "$python_venv/bin/python" && -f "$python_venv/.toolkit-ready" ]]; then
    current="$(python::fingerprint)" || return
    if [[ "$current" == "$(<"$python_venv/.toolkit-ready")" ]]; then
      python::binding && return 0
    else
      echo 'Python environment: Python, libalpm, or dependency configuration changed.' >&2
    fi
  fi
  echo 'Python environment not ready. From the toolkit checkout, move any old .venv aside and run mise run py:sync.' >&2
  return 1
}

python::dev_tool() {
  local name="$1"
  if [[ ! -x "$python_venv/bin/$name" ]]; then
    echo "Missing $name in the toolkit environment. Reprovision with mise run py:sync --dev." >&2
    return 1
  fi
}
