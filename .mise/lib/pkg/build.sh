# shellcheck shell=bash

pkg::resolve_dir() {
  local input="$1"
  local packages_dir="$2"
  local candidate

  if [[ -d "$input" ]]; then
    candidate="$input"
  elif [[ "$input" != */* && -d "$packages_dir/$input" ]]; then
    candidate="$packages_dir/$input"
  else
    echo "error: package not found: $input" >&2
    return 1
  fi

  (
    cd "$candidate" || exit 1
    pwd -P
  )
}

pkg::validate_dir() {
  local pkg_dir="$1"

  [[ -f "$pkg_dir/PKGBUILD" ]] || {
    echo "error: PKGBUILD not found: $pkg_dir/PKGBUILD" >&2
    return 1
  }
}

pkg::build_dir() {
  local pkg_dir="$1"

  pkg::validate_dir "$pkg_dir" || return

  local -a chroot_args=(
    -r "${CHROOT_DIR:?CHROOT_DIR not set}"
    -c
    -u
    -x failure
  )

  if [[ -d "${REPO_BASE:-}" ]]; then
    chroot_args+=(-D "$REPO_BASE")
  fi

  local -a makepkg_args=(
    --cleanbuild
  )

  echo "==> Building: $pkg_dir" >&2

  (
    cd "$pkg_dir" || exit 1
    export PKGDEST="${REPO_DIR:?REPO_DIR not set}"
    export LOGDEST="$PWD/logs"
    mkdir -p "$LOGDEST"

    makechrootpkg "${chroot_args[@]}" -- "${makepkg_args[@]}" || {
      rc=$?
      echo "error: makechrootpkg failed for: ${pkg_dir##*/} (exit $rc)" >&2
      return "$rc"
    }
  )
}

pkg::publish_outputs() {
  env -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB \
    "$task_lib_dir/packaging_env.py" publish-build "$1" "$2"
}

pkg::build_plan() {
  local pkg_dir marker
  local published=false

  if declare -F chroot::enable_repo >/dev/null 2>&1; then
    chroot::enable_repo || {
      echo "error: unable to configure the build chroot repository" >&2
      return 1
    }
  fi

  for pkg_dir in "${PKG_PLAN[@]}"; do
    # The mise task lock excludes cooperating writers. Direct or external writers
    # must stay idle while a build identifies its outputs by this timestamp.
    marker="$(mktemp)" || return 1
    if ! pkg::build_dir "$pkg_dir" || ! pkg::publish_outputs "$pkg_dir" "$marker"; then
      rm -f -- "$marker"
      return 1
    fi
    rm -f -- "$marker" || return 1
    published=true

    if declare -F chroot::enable_repo >/dev/null 2>&1; then
      chroot::enable_repo || {
        echo "error: unable to refresh the build chroot repository" >&2
        return 1
      }
    fi
  done

  if [[ "$published" == "true" ]] && declare -F repo::refresh_sync_db >/dev/null 2>&1; then
    : "${REPO_NAME:?REPO_NAME not set}"

    if ! repo::refresh_sync_db "$REPO_NAME"; then
      echo "error: packages were published, but the host sync database refresh failed" >&2
      return 1
    fi
  fi
}
