# shellcheck shell=bash

pkg::planner() {
  source "${BASH_SOURCE[0]%/*}/../python-env.sh"
  python::require >/dev/null || return
  python::clean "$python_venv/bin/python" -IB "$python_root/.mise/scripts/planner_cli.py" "$@"
}

pkg::read_plan() {
  local -n result_ref="$1"
  shift
  result_ref=()

  local fd pid path='' complete=false invalid=false
  local -a pending=()
  local -A seen=()
  exec {fd}< <("$@") || return
  pid=$!
  while LC_ALL=C IFS= read -r -d '' -u "$fd" path; do
    if [[ "$complete" == true ]]; then
      invalid=true
    elif [[ -z "$path" ]]; then
      complete=true
    else
      pending+=("$path")
    fi
  done
  exec {fd}<&-
  wait "$pid" || return
  if [[ "$complete" != true || "$invalid" == true || -n "$path" ]]; then
    echo 'error: invalid or incomplete package plan' >&2
    return 1
  fi
  for path in "${pending[@]}"; do
    if [[ -n "${seen[$path]+x}" ]]; then
      echo 'error: duplicate recipe in package plan' >&2
      return 1
    fi
    seen["$path"]=1
    pkg::validate_dir "$path" || return
  done
  result_ref=("${pending[@]}")
}

pkg::plan_and_build() {
  local -a PKG_PLAN=()
  # No setup may run until the producer and the entire frame have passed.
  pkg::read_plan PKG_PLAN pkg::planner paths "$@" || return
  if (( ${#PKG_PLAN[@]} == 0 )); then
    echo "No packages need building."
    return 0
  fi

  mise run repo:create || return
  mise run chroot:create || return
  pkg::build_plan
}
