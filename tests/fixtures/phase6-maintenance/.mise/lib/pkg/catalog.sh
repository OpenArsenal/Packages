# shellcheck shell=bash

declare -Ag PKG_PROVIDER_CANDIDATES=()

pkg::index_register() {
  local name="$1"
  local pkg_dir="$2"
  [[ -n "$name" ]] || return 0
  PKG_PROVIDER_CANDIDATES["$name"]+="${pkg_dir}"$'\n'
}

pkg::index_packages() {
  local packages_dir="$1"
  local pkg_dir name raw provide_name provide_op provide_ver pkgbase outputs provides

  PKG_PROVIDER_CANDIDATES=()
  shopt -s nullglob

  # Repository directory names are explicit identities and always win.
  for pkg_dir in "$packages_dir"/*; do
    [[ -f "$pkg_dir/PKGBUILD" ]] || continue
    pkg::cache_srcinfo "$pkg_dir" || { shopt -u nullglob; return 1; }
    pkg::index_register "${pkg_dir##*/}" "$pkg_dir"
  done

  # pkgbase/pkgname aliases fill only names that do not identify a directory.
  for pkg_dir in "$packages_dir"/*; do
    [[ -f "$pkg_dir/PKGBUILD" ]] || continue

    pkgbase="$(pkg::metadata_pkgbase "$pkg_dir")" || {
      echo "error: unable to read pkgbase for: $pkg_dir" >&2
      shopt -u nullglob
      return 1
    }
    outputs="$(pkg::metadata_outputs "$pkg_dir")" || {
      echo "error: unable to list package outputs for: $pkg_dir" >&2
      shopt -u nullglob
      return 1
    }

    pkg::index_register "$pkgbase" "$pkg_dir"
    while IFS= read -r name; do
      pkg::index_register "$name" "$pkg_dir"
    done <<<"$outputs"
  done

  # provides= entries are lowest-priority aliases.
  for pkg_dir in "$packages_dir"/*; do
    [[ -f "$pkg_dir/PKGBUILD" ]] || continue

    provides="$(pkg::metadata_provides "$pkg_dir")" || {
      echo "error: unable to list package providers for: $pkg_dir" >&2
      shopt -u nullglob
      return 1
    }

    while IFS= read -r raw; do
      provide_name=""
      provide_op=""
      provide_ver=""
      spec::parse "$raw" provide_name provide_op provide_ver
      pkg::index_register "$provide_name" "$pkg_dir"
    done <<<"$provides"
  done

  shopt -u nullglob
}

pkg::dir_outputs_name() {
  local pkg_dir="$1"
  local wanted="$2"
  local output outputs

  outputs="$(pkg::metadata_outputs "$pkg_dir")" || return 2
  while IFS= read -r output; do
    [[ "$output" == "$wanted" ]] && return 0
  done <<<"$outputs"

  return 1
}

# A versioned dependency is satisfied locally only by a real package output or
# an explicitly versioned provides= entry that meets the constraint.
pkg::provider_matches_version() {
  local pkg_dir="$1" wanted="$2" op="$3" ver="$4"
  local actual raw provide_name provide_op provide_ver provides

  if pkg::dir_outputs_name "$pkg_dir" "$wanted"; then
    actual="$(pkg::metadata_version "$pkg_dir")" || return 2
    if repo::version_satisfies "$actual" "$op" "$ver"; then
      return 0
    elif (( $? != 1 )); then
      return 2
    fi
  else
    local rc=$?
    (( rc == 1 )) || return "$rc"
  fi

  provides="$(pkg::metadata_provides "$pkg_dir")" || return 2
  while IFS= read -r raw; do
    provide_name=""
    provide_op=""
    provide_ver=""
    spec::parse "$raw" provide_name provide_op provide_ver
    [[ "$provide_name" == "$wanted" && "$provide_op" == '=' && -n "$provide_ver" ]] || continue
    if repo::version_satisfies "$provide_ver" "$op" "$ver"; then
      return 0
    elif (( $? != 1 )); then
      return 2
    fi
  done <<<"$provides"

  return 1
}
