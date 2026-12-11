#!/usr/bin/env bats
# build planning integration tests — existing behavior retained.
# Each test is independently isolated by bats-core; fixture subshells preserve
# the original EXIT-trap cleanup semantics.

setup() {
  load 'test_helper/common'
  bats_repo_setup
}

@test "Builds publish new outputs but reject stale and failed builds" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export TMPDIR="$tmp" REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/db" CHROOT_DIR="$tmp/chroot" REPO_NAME=test
  mkdir -p "$REPO_DIR" "$CHROOT_DIR" "$tmp/demo"
  touch "$tmp/demo/PKGBUILD"
  printf 'pkgbase = demo\n\tpkgver = 1\n\tpkgrel = 1\n\n pkgname = demo\n' >"$tmp/demo/.SRCINFO"
  touch "$REPO_DIR/demo-1-1-x86_64.pkg.tar.zst"

  source "$root/tests/fixtures/phase7-repo/.mise/lib/pkg/metadata.sh"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/pkg/build.sh"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/repo/update.sh"

  PKG_PLAN=("$tmp/demo")
  makechrootpkg() {
    case "${BUILD_MODE:-new}" in
      new) touch "$REPO_DIR/demo-2-1-x86_64.pkg.tar.zst" ;;
      same) touch "$REPO_DIR/demo-1-1-x86_64.pkg.tar.zst" ;;
      none) : ;;
      fail) return 7 ;;
    esac
  }
  pacman() {
    [[ "$1" == -Qp && "$2" == -- ]] || return 2
    case "${3##*/}" in
      demo-1-1-*) echo 'demo 1-1' ;;
      demo-2-1-*) echo 'demo 2-1' ;;
      *) return 2 ;;
    esac
  }
  repo-add() {
    if [[ "$1" == --help ]]; then echo '--wait-for-lock'; return 0; fi
    printf '%s\n' "$@" >"$tmp/published"
  }
  repo::refresh_sync_db() { touch "$tmp/sync-refreshed"; }

  BUILD_MODE=new pkg::build_plan >"$tmp/log" 2>&1 || fail "new version build failed: $(cat "$tmp/log")"
  grep -qF "$REPO_DIR/demo-2-1-x86_64.pkg.tar.zst" "$tmp/published" || fail 'new build version not published'
  ! grep -qF "$REPO_DIR/demo-1-1-x86_64.pkg.tar.zst" "$tmp/published" || fail 'stale version published'
  [[ -f "$tmp/sync-refreshed" ]] || fail 'sync refresh was skipped'
  [[ -z "$(find "$tmp" -mindepth 1 -maxdepth 1 -name 'tmp.*' -print)" ]] || fail 'build marker leaked on success'

  rm -f -- "$tmp/published" "$REPO_DIR/demo-2-1-x86_64.pkg.tar.zst"
  if BUILD_MODE=none pkg::build_plan >"$tmp/log" 2>&1; then
    fail 'build without a new archive published a stale one'
  fi
  [[ ! -e "$tmp/published" ]] || fail 'stale archive sent to repo-add'
  [[ -z "$(find "$tmp" -mindepth 1 -maxdepth 1 -name 'tmp.*' -print)" ]] || fail 'build marker leaked on failed publish'

  BUILD_MODE=same pkg::build_plan >"$tmp/log" 2>&1 || fail "same-version rebuild failed: $(cat "$tmp/log")"
  grep -qF "$REPO_DIR/demo-1-1-x86_64.pkg.tar.zst" "$tmp/published" || fail 'same-version rebuild not published'

  rm -f -- "$tmp/published"
  if BUILD_MODE=fail pkg::build_plan >"$tmp/log" 2>&1; then
    fail 'failed build reported as success'
  fi
  [[ ! -e "$tmp/published" ]] || fail 'failed build still published'
  [[ -z "$(find "$tmp" -mindepth 1 -maxdepth 1 -name 'tmp.*' -print)" ]] || fail 'build marker leaked on failed build'
  echo 'PASS build (new Git version, stale archive, same-version rebuild, failed build)'
  )
}

@test "Split-package publication requires complete output metadata" {
  (
  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/db"
  mkdir -p "$REPO_DIR"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/pkg/build.sh"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/repo/update.sh"
  touch "$tmp/marker"
  touch -t 200001010000.00 "$tmp/marker"
  touch "$REPO_DIR/alpha-1-1-x86_64.pkg.tar.zst" "$REPO_DIR/beta-1-1-x86_64.pkg.tar.zst"

  pkg::metadata_outputs() {
    printf 'alpha\n'
    if [[ "${OUTPUT_MODE:-complete}" == partial ]]; then return 47; fi
    printf 'beta\n'
  }
  repo::match_package_archives() {
    printf '%s/%s-1-1-x86_64.pkg.tar.zst\n' "$REPO_DIR" "$2"
  }
  repo::add_archives() { printf '%s\n' "${@:5}" >"$tmp/published"; }

  if OUTPUT_MODE=partial pkg::publish_outputs "$tmp/demo" "$tmp/marker" >"$tmp/log" 2>&1; then
    fail 'partial package output metadata was accepted'
  fi
  [[ ! -e "$tmp/published" ]] || fail 'partial package output metadata reached publication'

  OUTPUT_MODE=complete pkg::publish_outputs "$tmp/demo" "$tmp/marker" >"$tmp/log" 2>&1 ||
    fail "complete package output metadata rejected: $(cat "$tmp/log")"
  [[ "$(wc -l <"$tmp/published")" -eq 2 ]] || fail 'complete package output list was not published'
  grep -q '/alpha-1-1-x86_64.pkg.tar.zst' "$tmp/published" || fail 'missing alpha output'
  grep -q '/beta-1-1-x86_64.pkg.tar.zst' "$tmp/published" || fail 'missing beta output'
  echo 'PASS partial_package_outputs (partial output list blocks publication)'
  )
}

@test "Chroot repository setup errors stop subsequent builds" {
  (
  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export TMPDIR="$tmp" REPO_NAME=test
  local reference
  reference="$(bats_build_reference)"
  source "$reference/.mise/lib/pkg/build.sh"
  PKG_PLAN=("$tmp/first" "$tmp/second")
  chroot_calls=0

  chroot::enable_repo() {
    chroot_calls=$((chroot_calls + 1))
    case "${CHROOT_MODE:-ok}" in
      initial) return 47 ;;
      refresh) (( chroot_calls < 2 )) || return 48 ;;
    esac
    return 0
  }
  pkg::build_dir() { printf '%s\n' "$1" >>"$tmp/built"; }
  pkg::publish_outputs() { printf '%s\n' "$1" >>"$tmp/published"; }

  if CHROOT_MODE=initial pkg::build_plan >"$tmp/log" 2>&1; then
    fail 'build continued after initial chroot repository configuration failed'
  fi
  [[ ! -e "$tmp/built" && ! -e "$tmp/published" ]] ||
    fail 'build or publication began after initial chroot setup failure'

  chroot_calls=0
  if CHROOT_MODE=refresh pkg::build_plan >"$tmp/log" 2>&1; then
    fail 'build continued after chroot repository refresh failed'
  fi
  [[ "$(cat "$tmp/built")" == "$tmp/first" ]] || fail 'build continued past failing chroot refresh'
  [[ "$(cat "$tmp/published")" == "$tmp/first" ]] || fail 'unexpected publication after failing chroot refresh'
  echo 'PASS chroot_setup_failures (configuration errors stop later builds)'
  )
}

@test "Build publication refuses archives whose symlink targets are outside the served repo" {
  (
  local tmp package archive target
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export REPO_DIR="$tmp/served repo" REPO_DB="$tmp/served repo/test.db"
  mkdir -p "$REPO_DIR" "$tmp/recipe" "$tmp/outside"
  package="$tmp/recipe"
  archive="$REPO_DIR/demo-1-1-any.pkg.tar.zst"
  target="$tmp/outside/demo-1-1-any.pkg.tar.zst"

  touch "$package/PKGBUILD"
  printf 'pkgbase = demo\n\tpkgver = 1\n\tpkgrel = 1\npkgname = demo\n' >"$package/.SRCINFO"
  printf 'original database\n' >"$REPO_DB"
  cp "$REPO_DB" "$tmp/original.db"
  touch -t 202001010000.00 "$tmp/marker"
  printf 'outside package bytes\n' >"$target"
  ln -s "$target" "$archive"

  source "$root/tests/fixtures/phase7-repo/.mise/lib/pkg/metadata.sh"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/pkg/build.sh"
  source "$root/tests/fixtures/phase7-repo/.mise/lib/repo/update.sh"

  pacman() {
    [[ "$1" == -Qp && "$2" == -- ]] || return 2
    printf 'demo 1-1\n'
  }
  repo-add() {
    if [[ "$1" == --help ]]; then
      printf 'Usage: repo-add --wait-for-lock\n'
      return 0
    fi
    printf '%s\n' "$@" >"$tmp/repo-add-called"
    printf 'published\n' >>"$REPO_DB"
  }

  if pkg::publish_outputs "$package" "$tmp/marker" >"$tmp/log" 2>&1; then
    fail 'build publisher accepted a symlink pointing outside REPO_DIR'
  fi
  grep -Fq 'copy the archive into' "$tmp/log" ||
    fail 'build publisher omitted the archive-location diagnostic'
  [[ ! -e "$tmp/repo-add-called" ]] ||
    fail 'repo-add ran for a build output outside the served repository'
  cmp -s "$REPO_DB" "$tmp/original.db" ||
    fail 'build publisher changed the repository database despite rejection'

  # A real, freshly built archive directly in the repo is still publishable.
  rm "$archive"
  printf 'in-repository package bytes\n' >"$archive"
  pkg::publish_outputs "$package" "$tmp/marker" >"$tmp/log" 2>&1 ||
    fail "build publisher rejected an in-repository archive: $(cat "$tmp/log")"
  [[ -e "$tmp/repo-add-called" ]] ||
    fail 'build publisher did not invoke repo-add for a valid output'
  grep -Fxq "$archive" "$tmp/repo-add-called" ||
    fail 'build publisher selected the wrong archive'
  )
}

@test "Build tasks validate and plan before invoking privileged setup" {
  (
  local tmp task rc mode
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/packages with spaces/demo" "$tmp/repo"
  export PKGBUILDS_ROOT="$root" PACKAGES_DIR="$tmp/packages with spaces"
  export PACKAGES_FILE="$tmp/selected" REPO_DIR="$tmp/repo"
  export REPO_DB="$REPO_DIR/test.db" CHROOT_DIR="$tmp/chroot"
  export TEST_TMP="$tmp" PATH="$tmp/bin:$PATH"
  local toolkit="$tmp/toolkit"
  bats_task_toolkit "$toolkit"
  touch "$PACKAGES_DIR/demo/PKGBUILD"
  printf 'pkgbase = demo\n\tpkgver = 1\n\tpkgrel = 1\npkgname = demo\n' \
    >"$PACKAGES_DIR/demo/.SRCINFO"

  # The live mise scheduler processes #MISE depends before task execution.
  # Enforce the removal of unconditional setup dependencies as part of the
  # safety contract; direct Bash tests alone cannot observe scheduler edges.
  for task in build build-selected; do
    if grep -Eq '^#MISE[[:space:]]+depends=' "$root/.mise/tasks/pkg/$task"; then
      fail "pkg:$task still schedules setup before selection validation"
    fi
  done

  cat >"$tmp/bin/mise" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" == run ]] || exit 80
printf '%s\n' "$*" >>"$TEST_TMP/setup-calls"
case "$2" in
  repo:create) exit "${REPO_CREATE_STATUS:-0}" ;;
  chroot:create) exit 47 ;;
  *) exit 81 ;;
esac
MOCK
  cat >"$tmp/bin/bsdtar" <<'MOCK'
#!/usr/bin/env bash
case "$1" in
  -tf) printf 'demo/desc\n' ;;
  -xOf) printf '%%NAME%%\ndemo\n%%VERSION%%\n1-1\n%%FILENAME%%\ndemo-1-1-any.pkg.tar.zst\n' ;;
  *) exit 82 ;;
esac
MOCK
  cat >"$tmp/bin/vercmp" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" == "$2" ]] || exit 83
case "${VERCMP_MODE:-ok}" in
  fail) printf 'partial\n'; exit 84 ;;
  malformed) printf 'invalid\n'; exit 0 ;;
esac
printf '0\n'
MOCK
  chmod +x "$tmp/bin/"*

  : >"$PACKAGES_FILE"
  if bash "$toolkit/.mise/tasks/pkg/build-selected" >"$tmp/log" 2>&1; then
    fail 'empty selection was accepted'
  fi
  [[ ! -e "$tmp/setup-calls" ]] || fail 'empty selection invoked setup'

  printf 'missing-recipe\n' >"$PACKAGES_FILE"
  if bash "$toolkit/.mise/tasks/pkg/build-selected" >"$tmp/log" 2>&1; then
    fail 'invalid selection was accepted'
  fi
  [[ ! -e "$tmp/setup-calls" ]] || fail 'invalid selected recipe invoked setup'

  if usage_package=missing-recipe bash "$toolkit/.mise/tasks/pkg/build" >"$tmp/log" 2>&1; then
    fail 'invalid single package was accepted'
  fi
  [[ ! -e "$tmp/setup-calls" ]] || fail 'invalid single package invoked setup'

  # When the requested output is already published, neither task should
  # install repositories or provision a chroot.
  printf 'demo\n' >"$PACKAGES_FILE"
  touch "$REPO_DB"
  bash "$toolkit/.mise/tasks/pkg/build-selected" >"$tmp/log" 2>&1 ||
    fail "no-work selected build failed: $(cat "$tmp/log")"
  usage_package=demo bash "$toolkit/.mise/tasks/pkg/build" >"$tmp/log" 2>&1 ||
    fail "no-work single build failed: $(cat "$tmp/log")"
  [[ ! -e "$tmp/setup-calls" ]] || fail 'up-to-date packages still triggered setup'
  grep -Fq 'No packages need building.' "$tmp/log" ||
    fail 'no-work build did not report that setup was skipped'

  for mode in fail malformed; do
    if VERCMP_MODE="$mode" usage_package=demo bash "$toolkit/.mise/tasks/pkg/build" >"$tmp/log" 2>&1; then
      fail "build accepted $mode version comparison"
    fi
    [[ ! -e "$tmp/setup-calls" ]] || fail "$mode comparison reached privileged setup"
    grep -Eq 'unable to compare package versions|invalid vercmp result' "$tmp/log" || fail 'comparison failure was hidden'
  done

  # The setup call order must be repo:create then chroot:create. The
  # chroot mock deliberately fails, so no build or publication can begin.
  rm -f "$REPO_DB"
  for task in build build-selected; do
    local -a args=(env usage_package=demo bash "$toolkit/.mise/tasks/pkg/$task")
    rm -f "$tmp/setup-calls"
    if REPO_CREATE_STATUS=46 "${args[@]}" >"$tmp/log" 2>&1; then
      fail "pkg:$task ignored repository setup failure"
    else
      rc=$?
    fi
    [[ "$rc" -eq 46 && "$(cat "$tmp/setup-calls")" == 'run repo:create' ]] ||
      fail "pkg:$task continued past repository setup failure or changed its status: $rc"

    rm -f "$tmp/setup-calls"
    if "${args[@]}" >"$tmp/log" 2>&1; then
      fail "pkg:$task ignored chroot setup failure"
    else
      rc=$?
    fi
    [[ "$rc" -eq 47 ]] || fail "pkg:$task changed chroot setup failure status: $rc"
    [[ -f "$tmp/setup-calls" ]] || fail "pkg:$task did not invoke setup"
    [[ "$(cat "$tmp/setup-calls")" == $'run repo:create\nrun chroot:create' ]] ||
      fail "pkg:$task did not provision repository before chroot: $(cat "$tmp/setup-calls")"
  done
  )
}
