# shellcheck shell=bash

pkg::load_requested() {
  local packages_file="$1"
  local outvar_name="$2"
  local -n outvar="$outvar_name"
  local entries parent

  if [[ ! -f "$packages_file" ]]; then
    parent="$(dirname -- "$packages_file")" || return 1
    if [[ ! -e "$packages_file" && ! -L "$packages_file" && -d "$parent" && -x "$parent" && "${packages_file: -1}" != / ]]; then
      outvar=()
      return 0
    fi
    echo "error: invalid package selection file: $packages_file" >&2
    return 1
  fi

  # A process substitution would hide a failed sed/awk and could accept a
  # truncated package selection. Collect and check before modifying outvar.
  entries="$(
    set -o pipefail
    sed -e 's/\r$//' \
        -e 's/#.*$//' \
        -e 's/^[[:space:]]*//' \
        -e 's/[[:space:]]*$//' "$packages_file" |
      awk 'NF'
  )" || {
    echo "error: unable to read package selection: $packages_file" >&2
    return 1
  }

  outvar=()
  [[ -z "$entries" ]] || mapfile -t outvar <<<"$entries"
}
