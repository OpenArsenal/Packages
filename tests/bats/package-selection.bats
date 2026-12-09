#!/usr/bin/env bats
# package selection integration tests — existing behavior retained.
# Each test is independently isolated by bats-core; fixture subshells preserve
# the original EXIT-trap cleanup semantics.

setup() {
  load 'test_helper/common'
  bats_repo_setup
  export FIXTURE_DB="$BATS_TEST_TMPDIR/package db"
  mkdir -p "$BATS_TEST_TMPDIR/native"
  cat >"$BATS_TEST_TMPDIR/native/pacman-conf" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" == DBPath ]] || exit 97
printf '%s\n' "$FIXTURE_DB"
MOCK
  chmod +x "$BATS_TEST_TMPDIR/native/pacman-conf"
  export PATH="$BATS_TEST_TMPDIR/native:$PATH"
  local package
  for package in demo shared exclusive; do
    mkdir -p "$FIXTURE_DB/local/$package-1-1"
    printf '%%NAME%%\n%s\n\n%%VERSION%%\n1-1\n\n%%PACKAGER%%\nFixture Packager\n\n' "$package" \
      >"$FIXTURE_DB/local/$package-1-1/desc"
  done
}

@test "Installed-package selection preserves saved list on failures" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/packages/demo"
  export PKGBUILDS_ROOT="$root" PACKAGES_DIR="$tmp/packages" PACKAGES_FILE="$tmp/.packages" REPO_NAME=test PATH="$tmp/bin:$PATH"
  touch "$PACKAGES_DIR/demo/PKGBUILD"
  printf 'pkgbase = demo\n\tpkgname = demo\n' >"$PACKAGES_DIR/demo/.SRCINFO"
  printf 'existing-package\n# keep this comment\n' >"$PACKAGES_FILE"
  cp "$PACKAGES_FILE" "$tmp/original"

  cat >"$tmp/bin/pacman" <<'MOCK'
#!/usr/bin/env bash
case "$1" in
  -Sl)
    case "${SYNC_MODE:-ok}" in
      partial) printf 'test demo 1-1\n'; exit 37 ;;
      malformed) printf 'test demo\n' ;;
      duplicate) printf 'test demo 1-1\ntest demo 2-1\n' ;;
      absent) printf 'test other 1-1\n' ;;
      *) printf 'test demo 1-1 [installed]\n' ;;
    esac
    ;;
  -Q)
    [[ "${QUERY_MODE:-ok}" != partial ]] || printf 'demo 1-1\n'
    [[ "${QUERY_MODE:-ok}" == ok ]] || exit 37
    printf 'demo 1-1\n'
    ;;
  -Si)
    printf 'Repository : test\nName : demo\nVersion : 1-1\n'
    case "${SYNC_MODE:-ok}" in
      missing) printf '\n' ;;
      fail) printf 'Packager : partial\n'; exit 48 ;;
      absent) exit 99 ;;
      *) printf 'Packager : Fixture Packager\n\n' ;;
    esac
    ;;
  -Qi)
    printf 'Name : demo\nVersion : 1-1\n'
    case "${INFO_MODE:-ok}" in
      fail) printf 'Packager : partial\n'; exit 48 ;;
      missing) printf '\n' ;;
      warning) printf 'Packager : Fixture Packager\n\n'; echo 'native read failure' >&2 ;;
      none) printf 'Packager : None\n\n' ;;
      *) printf 'Packager : Fixture Packager\n\n' ;;
    esac
    ;;
  *) exit 2 ;;
esac
MOCK
  chmod +x "$tmp/bin/pacman"

  for mode in empty partial; do
    if QUERY_MODE="$mode" "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
      fail "selection succeeded after $mode installed-package query failure"
    fi
    cmp -s "$PACKAGES_FILE" "$tmp/original" || fail "selection changed after $mode query failure"
    ! grep -q '^Wrote' "$tmp/log" || fail 'failed selection reported a write'
  done

  if QUERY_MODE=partial usage_dry_run=true "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
    fail 'selection dry-run accepted a failed installed-package query'
  fi
  cmp -s "$PACKAGES_FILE" "$tmp/original" || fail 'failed dry-run changed saved selection'

  : >"$tmp/not-a-directory"
  for invalid_dir in "$tmp/missing" "$tmp/not-a-directory"; do
    if PACKAGES_DIR="$invalid_dir" QUERY_MODE=ok "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
      fail "selection accepted invalid source directory: $invalid_dir"
    fi
    cmp -s "$PACKAGES_FILE" "$tmp/original" || fail 'invalid source directory modified saved selection'
    grep -Fq "$invalid_dir" "$tmp/log" || fail 'invalid directory diagnostic omitted path'
  done

  for mode in fail missing warning none; do
    if INFO_MODE="$mode" QUERY_MODE=ok "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
      fail "selection accepted invalid installed metadata: $mode"
    fi
    cmp -s "$PACKAGES_FILE" "$tmp/original" || fail "invalid $mode metadata modified saved selection"
    grep -Fq 'demo' "$tmp/log" || fail "metadata error did not identify package: $mode"
  done

  if INFO_MODE=fail QUERY_MODE=ok usage_dry_run=true "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
    fail 'selection dry-run accepted failed installed metadata'
  fi
  cmp -s "$PACKAGES_FILE" "$tmp/original" || fail 'failed metadata dry-run changed saved selection'

  for mode in partial malformed duplicate missing fail; do
    if SYNC_MODE="$mode" "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1; then
      fail "selection accepted $mode sync metadata"
    fi
    cmp -s "$PACKAGES_FILE" "$tmp/original" || fail "$mode sync metadata modified the saved selection"
  done
  SYNC_MODE=absent usage_dry_run=true "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1 ||
    fail 'a genuinely absent sync entry should not fail selection'
  [[ -z "$(cat "$tmp/log")" ]] || fail 'an absent sync entry was selected'

  QUERY_MODE=ok usage_dry_run=true "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1 || fail 'valid selection dry-run failed'
  [[ "$(cat "$tmp/log")" == demo ]] || fail 'dry-run did not list selected package'
  cmp -s "$PACKAGES_FILE" "$tmp/original" || fail 'successful dry-run changed saved selection'

  QUERY_MODE=ok "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1 || fail "successful selection failed: $(cat "$tmp/log")"
  [[ "$(cat "$PACKAGES_FILE")" == demo ]] || fail 'successful selection did not update saved list'
  echo 'PASS select_installed (failed queries and invalid source paths preserve saved list)'
  )
}

@test "Incomplete selection files and recipe outputs fail atomically" {
  (
  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/packages/demo"
  touch "$tmp/packages/demo/PKGBUILD"
  printf 'pkgbase = demo\n\tpkgname = demo\n' >"$tmp/packages/demo/.SRCINFO"
  local reference
  reference="$(bats_build_reference)"
  source "$reference/.mise/lib/pkg/list.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg/metadata.sh"

  printf '  # comment\r\n  demo  # selected\r\n\nother\n' >"$tmp/.packages"
  local -a selected=(sentinel)
  pkg::load_requested "$tmp/.packages" selected || fail 'valid selection list rejected'
  [[ "${selected[*]}" == 'demo other' ]] ||
    fail 'valid selection comments and whitespace parsed incorrectly'

  # Simulate tools that emit a partial list before failing. These failures
  # must not mutate the caller's selection even when some lines were printed.
  sed() { printf 'demo\n'; return 47; }
  selected=(sentinel)
  if pkg::load_requested "$tmp/.packages" selected >"$tmp/log" 2>&1; then
    fail 'selection accepted partial output from failed sed'
  fi
  [[ "${selected[*]}" == sentinel ]] || fail 'failed sed changed loaded selection'
  unset -f sed

  awk() { printf 'demo\n'; return 48; }
  if pkg::load_requested "$tmp/.packages" selected >"$tmp/log" 2>&1; then
    fail 'selection accepted partial output from failed awk'
  fi
  [[ "${selected[*]}" == sentinel ]] || fail 'failed awk changed loaded selection'
  unset -f awk

  : >"$tmp/.packages"
  pkg::load_requested "$tmp/.packages" selected || fail 'empty selection list rejected'
  [[ "${#selected[@]}" -eq 0 ]] || fail 'empty selection contained a phantom package'
  pkg::load_requested "$tmp/not-present" selected || fail 'missing selection file rejected'
  [[ "${#selected[@]}" -eq 0 ]] || fail 'missing selection file did not clear selection'

  ln -s "$tmp/missing-target" "$tmp/dangling"
  for bad_selection in "$tmp/packages" "$tmp/dangling" "$tmp/missing-parent/.packages"; do
    selected=(sentinel)
    if pkg::load_requested "$bad_selection" selected >"$tmp/log" 2>&1; then
      fail "invalid selection was treated as missing: $bad_selection"
    fi
    [[ "${selected[*]}" == sentinel ]] || fail 'invalid selection changed the output array'
  done
  source "$root/tests/fixtures/phase5a-installed/.mise/lib/pkg/list.sh"
  if pkg::write_selected "$tmp/packages" demo >"$tmp/log" 2>&1; then
    fail 'selection writer accepted a directory destination'
  fi
  [[ -z "$(find "$tmp/packages" -maxdepth 1 -type f -print)" ]] || fail 'selection writer created a file inside the destination'

  pkg::metadata_outputs() {
    printf 'demo\n'
    [[ "${OUTPUT_MODE:-ok}" != partial ]] || return 49
  }
  pacman() {
    case "$1" in
      -Sl) printf 'demo demo 1-1\n' ;;
      -Q) printf 'demo 1-1\n' ;;
      -Qi|-Si) printf 'Packager : Fixture Packager\n' ;;
      *) return 2 ;;
    esac
  }

  selected=(sentinel)
  if OUTPUT_MODE=partial pkg::installed_selected "$tmp/packages" demo selected >"$tmp/log" 2>&1; then
    fail 'installed selection accepted partially failed metadata outputs'
  fi
  [[ "${selected[*]}" == sentinel ]] || fail 'partial package metadata changed selected outputs'
  grep -q 'unable to read package outputs' "$tmp/log" ||
    fail 'partial package metadata diagnostic disappeared'

  OUTPUT_MODE=ok pkg::installed_selected "$tmp/packages" demo selected ||
    fail 'valid installed selection rejected'
  [[ "${selected[*]}" == demo ]] || fail 'valid installed selection did not choose demo'

  echo 'PASS selection_input_failures (partial list and recipe reads fail without changing selection)'
  )
}

@test "Ambiguous installed outputs only select recipes that actually provide them" {
  (
  local tmp packages dir
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  packages="$tmp/packages"
  mkdir -p "$packages/shared-alt" "$packages/shared-extra" "$packages/shared"
  for dir in "$packages"/*; do
    touch "$dir/PKGBUILD"
  done
  printf 'pkgbase = shared-alt\n\tpkgname = shared\n' >"$packages/shared-alt/.SRCINFO"
  printf 'pkgbase = shared-extra\n\tpkgname = shared\n' >"$packages/shared-extra/.SRCINFO"
  printf 'pkgbase = unrelated\n\tpkgname = unrelated\n' >"$packages/shared/.SRCINFO"

  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg/metadata.sh"
  source "$root/tests/fixtures/phase5a-installed/.mise/lib/pkg/list.sh"

  pacman() {
    case "$1" in
      -Sl) printf 'test shared 1-1\n' ;;
      -Q) printf 'shared 1-1\n' ;;
      -Qi|-Si) printf 'Packager : Fixture Packager\n' ;;
      *) return 2 ;;
    esac
  }

  local -a selected=(sentinel)
  pkg::installed_selected "$packages" test selected >"$tmp/log" 2>&1 ||
    fail "ambiguous installed-package lookup failed: $(cat "$tmp/log")"
  [[ "${#selected[@]}" -eq 0 ]] ||
    fail "unrelated exact-name recipe selected: ${selected[*]}"
  grep -Fq "ambiguous installed package 'shared'" "$tmp/log" ||
    fail 'ambiguous output did not produce a warning'

  # When the exact-name directory actually provides the output, prefer it.
  printf 'pkgbase = shared\n\tpkgname = shared\n' >"$packages/shared/.SRCINFO"
  pkg::metadata_cache_reset
  pkg::installed_selected "$packages" test selected >"$tmp/log" 2>&1 ||
    fail "exact-name provider lookup failed: $(cat "$tmp/log")"
  [[ "${selected[*]}" == shared ]] ||
    fail "valid exact-name provider was not preferred: ${selected[*]}"
  )
}

@test "Installed selection preserves candidate paths under source roots containing spaces" {
  (
  local tmp packages
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  packages="$tmp/source tree"
  mkdir -p "$packages/alternate" "$packages/shared" "$tmp/bin"
  touch "$packages/alternate/PKGBUILD" "$packages/shared/PKGBUILD"

  # alternate provides both installed outputs; shared is an overlapping
  # alternative. With a space in the source root, whitespace-split candidate
  # paths failed to recognize that alternate already covered 'shared'.
  printf 'pkgbase = alternate\n\tpkgname = exclusive\n\tpkgname = shared\n' \
    >"$packages/alternate/.SRCINFO"
  printf 'pkgbase = shared\n\tpkgname = shared\n' \
    >"$packages/shared/.SRCINFO"

  cat >"$tmp/bin/pacman" <<'MOCK'
#!/usr/bin/env bash
case "$1" in
  -Sl) printf 'test exclusive 1-1\ntest shared 1-1\n' ;;
  -Q) while IFS= read -r name; do printf '%s 1-1\n' "$name"; done <<<"$PACMAN_INSTALLED" ;;
  -Qi|-Si)
    shift 2
    for target; do
      [[ "$target" != */* ]] || printf 'Repository : %s\n' "${target%/*}"
      printf 'Name : %s\nVersion : 1-1\nPackager : Fixture Packager\n\n' "${target##*/}"
    done
    ;;
  *) exit 2 ;;
esac
MOCK
  chmod +x "$tmp/bin/pacman"
  export PKGBUILDS_ROOT="$root" PACKAGES_DIR="$packages"
  export PACKAGES_FILE="$tmp/saved selection" REPO_NAME=test PATH="$tmp/bin:$PATH"
  export PACMAN_INSTALLED=$'exclusive\nshared'
  printf 'original\n' >"$PACKAGES_FILE"

  usage_dry_run=true "$root/.mise/tasks/pkg/select-installed" >"$tmp/dry-run" 2>"$tmp/log" ||
    fail "spaced-root dry-run failed: $(cat "$tmp/log")"
  [[ "$(cat "$tmp/dry-run")" == alternate ]] ||
    fail "spaced-root dry-run selected an extra recipe: $(cat "$tmp/dry-run")"
  [[ "$(cat "$PACKAGES_FILE")" == original ]] ||
    fail 'spaced-root dry-run changed the saved selection'
  ! grep -q 'ambiguous installed package' "$tmp/log" ||
    fail 'already-covered output was reported ambiguous'

  "$root/.mise/tasks/pkg/select-installed" >"$tmp/log" 2>&1 ||
    fail "spaced-root saved selection failed: $(cat "$tmp/log")"
  [[ "$(cat "$PACKAGES_FILE")" == alternate ]] ||
    fail "spaced-root saved selection included an unwanted provider: $(cat "$PACKAGES_FILE")"
  grep -Fq 'Wrote 1 package(s)' "$tmp/log" ||
    fail 'selection reported the wrong number of recipes'

  # Without the unique output, the direct matching provider is preferred,
  # but only because its directory is a full-path match to the output.
  PACMAN_INSTALLED=shared usage_dry_run=true \
    "$root/.mise/tasks/pkg/select-installed" >"$tmp/dry-run" 2>"$tmp/log" ||
    fail "spaced-root exact match failed: $(cat "$tmp/log")"
  [[ "$(cat "$tmp/dry-run")" == shared ]] ||
    fail "spaced-root exact match selected the wrong provider: $(cat "$tmp/dry-run")"
  )
}
