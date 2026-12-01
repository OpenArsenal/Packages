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

pkg::selection_query() {
  local diagnostics
  # libalpm can log an inspection failure even when pacman returns 0.
  diagnostics="$(LC_ALL=C "$@" 2>&1 >&3)" || return 1
  [[ -z "$diagnostics" ]]
} 3>&1

pkg::pacman_info_value() {
  local mode="$1"
  local target="$2"
  local field="$3"
  local info

  info="$(pkg::selection_query pacman "-${mode}i" -- "$target")" || return 1

  awk -F ':' -v field="$field" '
    {
      key=$1
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)

      if (key == field) {
        sub(/^[^:]*:[[:space:]]*/, "", $0)
        print
        exit
      }
    }
  ' <<<"$info"
}

pkg::selection_descriptor_complete() {
  local descriptor="$1" name="$2" version="$3"
  [[ -f "$descriptor" && -r "$descriptor" ]] || return 1

  # Assert the stanzas that pacman needs for provenance. The local cache can
  # synthesize Name and Version from the directory even if desc omits them.
  LC_ALL=C PKG_NAME="$name" PKG_VERSION="$version" awk '
    BEGIN { RS = ""; FS = "\n" }
    $1 !~ /^%[A-Z0-9_]+%$/ || NF < 2 || index($0, sprintf("%c", 0)) { bad = 1 }
    $1 == "%NAME%" && (NF != 2 || $2 != ENVIRON["PKG_NAME"] || ++names != 1) { bad = 1 }
    $1 == "%VERSION%" && (NF != 2 || $2 != ENVIRON["PKG_VERSION"] || ++versions != 1) { bad = 1 }
    $1 == "%PACKAGER%" && (NF != 2 || $2 !~ /[^[:space:]]/ || ++packagers != 1) { bad = 1 }
    END { exit (bad || names != 1 || versions != 1 || packagers != 1) }
  ' "$descriptor"
}

pkg::installed_selected() {
  local packages_dir="$1"
  local repo_name="$2"
  local outvar_name="$3"
  local -n selected_packages_ref="$outvar_name"

  [[ -d "$packages_dir" && -r "$packages_dir" && -x "$packages_dir" ]] || {
    echo "error: package source directory missing or unreadable: $packages_dir" >&2
    return 1
  }

  local repo_listing listed_repo name version
  repo_listing="$(pkg::selection_query pacman -Sl -- "$repo_name")" || {
    echo "error: pacman repository unavailable: $repo_name" >&2
    echo "       configure and refresh the repository before selecting installed packages" >&2
    return 1
  }

  declare -A published=()
  while read -r listed_repo name version _; do
    [[ -n "$listed_repo" ]] || continue
    if [[ "$listed_repo" != "$repo_name" || -z "$name" || -z "$version" ]]; then
      echo "error: invalid pacman repository listing: $repo_name" >&2
      return 1
    fi
    published["$name"]=1
  done <<<"$repo_listing"

  declare -A installed=()
  # Keep each complete source path in an array. Output-to-directory maps store
  # only numeric array indexes, never whitespace-delimited filesystem paths.
  declare -a candidate_dirs=()
  declare -a candidate_ids=()
  declare -A output_dir_ids=()
  declare -A output_count=()
  declare -A repo_installed=()
  declare -A selected_dirs=()

  local pkg_dir output outputs candidate candidate_id exact_dir
  local installed_packager repo_packager
  local covered installed_rows extra dbpath='' descriptor

  installed_rows="$(pkg::selection_query pacman -Q)" || {
    echo "error: unable to list installed packages" >&2
    return 1
  }

  while read -r name version extra; do
    [[ -n "$name" ]] || continue
    if [[ -z "$version" || -n "$extra" || "$name" == */* || "$version" == */* || -n "${installed[$name]+x}" ]]; then
      echo 'error: invalid installed package listing' >&2
      return 1
    fi
    installed["$name"]="$version"
  done <<<"$installed_rows"

  shopt -s nullglob

  for pkg_dir in "$packages_dir"/*; do
    [[ -f "$pkg_dir/PKGBUILD" ]] || continue
    pkg::cache_srcinfo "$pkg_dir" || { shopt -u nullglob; return 1; }
    outputs="$(pkg::metadata_outputs "$pkg_dir")" || {
      echo "error: unable to read package outputs: $pkg_dir" >&2
      shopt -u nullglob
      return 1
    }
    if [[ -z "$outputs" ]]; then
      echo "error: no package outputs declared: $pkg_dir" >&2
      shopt -u nullglob
      return 1
    fi

    candidate_id="${#candidate_dirs[@]}"
    candidate_dirs+=("$pkg_dir")
    while IFS= read -r output; do
      [[ -n "$output" ]] || continue
      output_dir_ids["$output"]+="$candidate_id "
      (( output_count["$output"] += 1 ))
    done <<<"$outputs"
  done

  for output in "${!output_dir_ids[@]}"; do
    [[ -n "${installed[$output]+x}" && -n "${published[$output]+x}" ]] || continue

    if [[ -z "$dbpath" ]]; then
      if ! dbpath="$(pkg::selection_query pacman-conf DBPath)" || [[ "$dbpath" != /* || "$dbpath" == *$'\n'* ]]; then
        echo 'error: unable to resolve pacman DBPath' >&2
        return 1
      fi
    fi
    descriptor="${dbpath%/}/local/$output-${installed[$output]}/desc"
    if ! pkg::selection_descriptor_complete "$descriptor" "$output" "${installed[$output]}"; then
      echo "error: incomplete installed package descriptor: $output" >&2
      return 1
    fi
    installed_packager="$(pkg::pacman_info_value Q "$output" Packager)" || {
      echo "error: unable to read installed package metadata: $output" >&2
      return 1
    }
    [[ -n "$installed_packager" && "$installed_packager" != None ]] || {
      echo "error: missing packager in installed package metadata: $output" >&2
      return 1
    }

    if ! repo_packager="$(pkg::pacman_info_value S "$repo_name/$output" Packager)" || [[ -z "$repo_packager" || "$repo_packager" == None ]]; then
      echo "error: unable to read repository package metadata: $repo_name/$output" >&2
      return 1
    fi
    [[ "$installed_packager" == "$repo_packager" ]] || continue

    repo_installed["$output"]=1
  done

  # Unique outputs identify their source directory unambiguously.
  for output in "${!repo_installed[@]}"; do
    (( output_count["$output"] == 1 )) || continue
    read -r -a candidate_ids <<<"${output_dir_ids[$output]}"
    candidate="${candidate_dirs[${candidate_ids[0]}]}"
    selected_dirs["$candidate"]=1
  done

  # Shared outputs are already covered when a more specific installed output
  # selected one of their source directories. Otherwise prefer an exact
  # repository directory-name match, and warn rather than guessing.
  for output in "${!repo_installed[@]}"; do
    (( output_count["$output"] > 1 )) || continue

    read -r -a candidate_ids <<<"${output_dir_ids[$output]}"
    covered=false

    for candidate_id in "${candidate_ids[@]}"; do
      candidate="${candidate_dirs[$candidate_id]}"
      if [[ -n "${selected_dirs[$candidate]+x}" ]]; then
        covered=true
        break
      fi
    done

    [[ "$covered" == "true" ]] && continue

    exact_dir="$packages_dir/$output"
    # Compare complete candidate paths directly, never as substrings.
    for candidate_id in "${candidate_ids[@]}"; do
      candidate="${candidate_dirs[$candidate_id]}"
      if [[ "$candidate" == "$exact_dir" && -f "$exact_dir/PKGBUILD" ]]; then
        selected_dirs["$exact_dir"]=1
        covered=true
        break
      fi
    done
    [[ "$covered" == "true" ]] && continue

    echo "warning: ambiguous installed package '$output'; skipping source selection" >&2
  done

  selected_packages_ref=()
  for pkg_dir in "$packages_dir"/*; do
    [[ -n "${selected_dirs[$pkg_dir]+x}" ]] || continue
    selected_packages_ref+=("${pkg_dir##*/}")
  done

  shopt -u nullglob
}

pkg::write_selected() (
  local packages_file="$1"
  shift

  local tmp
  if [[ ( -e "$packages_file" || -L "$packages_file" ) && ! -f "$packages_file" ]]; then
    echo "error: invalid package selection destination: $packages_file" >&2
    return 1
  fi
  tmp="$(mktemp -- "${packages_file}.XXXXXX")" || return 1
  trap 'rm -f -- "$tmp"' EXIT

  if (( $# > 0 )); then
    printf '%s\n' "$@" >"$tmp" || return 1
  else
    : >"$tmp" || return 1
  fi

  mv -T -- "$tmp" "$packages_file"
)
