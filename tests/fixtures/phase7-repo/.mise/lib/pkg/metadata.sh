# shellcheck shell=bash

declare -Ag PKG_SRCINFO_CACHE=()

pkg::cache_srcinfo() {
  local pkg_dir="$1"
  local srcinfo

  [[ -n "${PKG_SRCINFO_CACHE[$pkg_dir]+x}" ]] && return 0

  if [[ -f "$pkg_dir/.SRCINFO" ]]; then
    srcinfo="$(<"$pkg_dir/.SRCINFO")" || return 1
  else
    # A failed makepkg can emit partial output. Cache only after success,
    # otherwise a later read could treat the incomplete data as valid.
    srcinfo="$(
      cd "$pkg_dir" || exit 1
      makepkg --printsrcinfo
    )" || return 1
  fi

  PKG_SRCINFO_CACHE["$pkg_dir"]="$srcinfo"
}

pkg::metadata_values() {
  local pkg_dir="$1"
  local key="$2"

  pkg::cache_srcinfo "$pkg_dir" || return

  awk -v key="$key" '
    {
      line=$0
      sub(/^[[:space:]]+/, "", line)
      prefix=key " = "
      if (index(line, prefix) == 1) {
        print substr(line, length(prefix) + 1)
      }
    }
  ' <<<"${PKG_SRCINFO_CACHE[$pkg_dir]}"
}

pkg::metadata_outputs() {
  local values
  values="$(pkg::metadata_values "$1" pkgname)" || return 1
  printf '%s\n' "$values" | awk 'NF' | sort -u
}
