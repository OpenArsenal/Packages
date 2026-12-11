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
