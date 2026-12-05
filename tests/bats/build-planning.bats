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

@test "Dependency planner preserves version constraints" {
  (
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/spec.sh"
  source "$root/tests/fixtures/bash-planner.sh"
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  REPO_DIR="$tmp/repo"
  pkg::metadata_deps() { echo 'nodejs>=22.12.0'; }
  pkg::dir_outputs_name() { return 1; }
  repo::is_dep_satisfied() { printf '%s|%s|%s\n' "$2" "$3" "$4" >"$tmp/check"; }
  pkg::plan_deps "$tmp/demo" demo || fail 'dependency planning failed'
  [[ "$(cat "$tmp/check")" == 'nodejs|>=|22.12.0' ]] || fail 'planner omitted dependency constraint'
  echo 'PASS deps (planner preserves dependency constraints)'
  )
}

@test "Repository index handles versioned virtual providers" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/repo"
  export REPO_DB="$tmp/repo/test.db"
  touch "$REPO_DB"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/spec.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo/inspect.sh"

  bsdtar() {
    case "$1" in
      -tf) printf 'electron40/desc\nelectron41/desc\n' ;;
      -xOf) cat <<'MOCK'
%NAME%
electron40-castlab
%VERSION%
40.10.6+wvcus
%PROVIDES%
electron-castlab=40.10.6+wvcus
plain-capability

%NAME%
electron41-castlab
%VERSION%
41.10.7+wvcus
%PROVIDES%
electron-castlab=41.10.7+wvcus
MOCK
      ;;
      *) return 2 ;;
    esac
  }
  vercmp() {
    [[ "$1" == "$2" ]] && { echo 0; return 0; }
    case "$1:$2" in
      40.*:41.*|40.*:42.*) echo -1 ;;
      41.*:40.*|41.*:39.*|40.*:39.*) echo 1 ;;
      *) echo "unexpected vercmp: $1 vs $2" >&2; return 3 ;;
    esac
  }

  repo::index_build "$tmp/repo" || fail 'provider index failed'
  repo::is_dep_satisfied "$tmp/repo" electron-castlab '=' '40.10.6+wvcus' || fail 'older exact provider rejected'
  repo::is_dep_satisfied "$tmp/repo" electron-castlab '<' '41.10.7+wvcus' || fail 'older provider failed upper bound'
  repo::is_dep_satisfied "$tmp/repo" electron-castlab '<=' '40.10.6+wvcus' || fail 'older provider failed inclusive upper bound'
  repo::is_dep_satisfied "$tmp/repo" electron-castlab '=' '41.10.7+wvcus' || fail 'newer exact provider rejected'
  repo::is_dep_satisfied "$tmp/repo" electron-castlab '>=' '41.10.7+wvcus' || fail 'newer provider failed lower bound'
  if repo::is_dep_satisfied "$tmp/repo" electron-castlab '<' '40.10.6+wvcus'; then
    fail 'accepted unsatisfied upper bound'
  fi
  if repo::is_dep_satisfied "$tmp/repo" electron-castlab '=' '39.0.0'; then
    fail 'accepted nonexistent provider version'
  fi
  repo::is_dep_satisfied "$tmp/repo" plain-capability '' '' || fail 'unversioned provider disappeared'
  if repo::is_dep_satisfied "$tmp/repo" plain-capability '>=' '40.10.6+wvcus'; then
    fail 'unversioned provider satisfied versioned requirement'
  fi
  repo::is_dep_satisfied "$tmp/repo" electron40-castlab '=' '40.10.6+wvcus' || fail 'package identity lookup changed'
  echo 'PASS provider_versions (multiple providers, exact and upper bounds)'
  )
}

@test "Planning errors and dependency cycles prevent builds" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$REPO_DIR" "$tmp/packages"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"

  recipe() {
    local name="$1" dependency="${2:-}"
    local dir="$tmp/packages/$name"
    mkdir -p "$dir"
    printf 'pkgname=%s\npkgver=1\npkgrel=1\n' "$name" >"$dir/PKGBUILD"
    printf 'pkgbase = %s\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = %s\n' \
      "$name" "$name" >"$dir/.SRCINFO"
    [[ -z "$dependency" ]] || printf '\tdepends = %s\n' "$dependency" >>"$dir/.SRCINFO"
  }

  recipe missing missing-dep
  recipe good
  recipe cycle-a cycle-b
  recipe cycle-b cycle-a

  # Exercise the entire plan/build boundary without Arch or a real chroot.
  repo::is_dep_satisfied() { return 1; }
  pkg::pacman_can_resolve() { return 1; }
  pkg::build_plan() { touch "$tmp/build-ran"; }

  if pkg::build_selected "$tmp/packages" false missing good >"$tmp/log" 2>&1; then
    fail 'build proceeded after unresolved dependency'
  fi
  grep -q 'unresolved dependency' "$tmp/log" || fail 'missing dependency diagnostic disappeared'
  [[ ! -e "$tmp/build-ran" ]] || fail 'build started after an unresolved dependency'

  if pkg::build_selected "$tmp/packages" false cycle-a >"$tmp/log" 2>&1; then
    fail 'build proceeded after dependency cycle'
  fi
  grep -q 'dependency cycle detected' "$tmp/log" || fail 'cycle diagnostic disappeared'
  [[ ! -e "$tmp/build-ran" ]] || fail 'build started after a cycle'

  # A broken database must stop the build before metadata/dependency fallback.
  REPO_DB="$tmp/broken.db"
  touch "$REPO_DB"
  repo::index_reset
  bsdtar() { return 47; }
  if pkg::build_selected "$tmp/packages" false good >"$tmp/log" 2>&1; then
    fail 'build proceeded after repository index read failed'
  fi
  grep -q 'unable to inspect repository database' "$tmp/log" ||
    fail 'repository index failure diagnostic disappeared'
  [[ ! -e "$tmp/build-ran" ]] || fail 'build started with unreadable repository index'

  REPO_DB="$tmp/missing.db"
  repo::index_reset
  pkg::cache_srcinfo() { return 47; }
  if pkg::build_selected "$tmp/packages" false good >"$tmp/log" 2>&1; then
    fail 'build proceeded after metadata indexing failed'
  fi
  [[ ! -e "$tmp/build-ran" ]] || fail 'build started after metadata indexing failed'
  echo 'PASS planner_failures (unresolved deps, cycles, and unreadable metadata or index stop builds)'
  )
}

@test "Versioned dependencies choose compatible local providers" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$REPO_DIR" "$tmp/packages"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"

  recipe() {
    local name="$1" dependency="${2:-}" provided="${3:-}"
    local dir="$tmp/packages/$name"
    mkdir -p "$dir"
    touch "$dir/PKGBUILD"
    printf 'pkgbase = %s\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = %s\n' \
      "$name" "$name" >"$dir/.SRCINFO"
    [[ -z "$dependency" ]] || printf '\tdepends = %s\n' "$dependency" >>"$dir/.SRCINFO"
    [[ -z "$provided" ]] || printf '\tprovides = %s\n' "$provided" >>"$dir/.SRCINFO"
  }

  recipe consumer 'shared>=2'
  recipe impossible 'shared>=3'
  recipe provider-one '' 'shared=1'
  recipe provider-two '' 'shared=2'
  recipe provider-unversioned '' shared

  vercmp() {
    local a="$1" b="$2"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 48
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0; fi
  }
  repo::is_dep_satisfied() { return 1; }
  pkg::pacman_can_resolve() { return 1; }

  pkg::plan_selected "$tmp/packages" false consumer >"$tmp/log" 2>&1 ||
    fail "compatible local provider was rejected: $(cat "$tmp/log")"
  [[ "${PKG_PLAN[*]}" == "$tmp/packages/provider-two $tmp/packages/consumer" ]] ||
    fail "versioned dependency selected wrong provider: ${PKG_PLAN[*]}"

  if pkg::plan_selected "$tmp/packages" false impossible >"$tmp/log" 2>&1; then
    fail 'incompatible local provider satisfied a versioned dependency'
  fi
  grep -q 'unresolved dependency' "$tmp/log" ||
    fail 'missing diagnostic for incompatible local provider'
  echo 'PASS versioned_local_providers (compatible alias selected, incompatible rejected)'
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

@test "Upper-bound dependencies rebuild compatible local providers" {
  (
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$REPO_DIR" "$tmp/packages"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"

  mkdir -p "$tmp/packages/foo" "$tmp/packages/app"
  touch "$tmp/packages/foo/PKGBUILD" "$tmp/packages/app/PKGBUILD"
  printf 'pkgbase = foo\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = foo\n' >"$tmp/packages/foo/.SRCINFO"
  printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = foo<2\n\npkgname = app\n' >"$tmp/packages/app/.SRCINFO"

  # Model the real repository index with a newer but incompatible foo 3-1.
  # Compare numeric fixture versions, not Arch's implementation of vercmp.
  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0; fi
  }
  pkg::pacman_can_resolve() { return 1; }
  repo::index_reset
  REPO_INDEX_DIR="$REPO_DIR"
  REPO_PACKAGE_VERSION[foo]='3-1'

  pkg::plan_selected "$tmp/packages" false app >"$tmp/log" 2>&1 ||
    fail "compatible foo 1 recipe rejected: $(cat "$tmp/log")"
  [[ "${PKG_PLAN[*]}" == "$tmp/packages/foo $tmp/packages/app" ]] ||
    fail "foo 1 must be built before app requiring foo<2: ${PKG_PLAN[*]}"

  # If foo was selected and skipped first, the later constraint must promote
  # that already-visited recipe into the build plan before the application.
  pkg::plan_selected "$tmp/packages" false foo app >"$tmp/log" 2>&1 ||
    fail "compatible foo 1 recipe rejected after earlier selection: $(cat "$tmp/log")"
  [[ "${PKG_PLAN[*]}" == "$tmp/packages/foo $tmp/packages/app" ]] ||
    fail "skipped foo was not restored to the plan: ${PKG_PLAN[*]}"

  # Do not rebuild foo when the repository already satisfies the constraint.
  REPO_PACKAGE_VERSION[foo]='1-1'
  pkg::plan_selected "$tmp/packages" false app >"$tmp/log" 2>&1 ||
    fail "compatible published foo 1 was not accepted: $(cat "$tmp/log")"
  [[ "${PKG_PLAN[*]}" == "$tmp/packages/app" ]] ||
    fail "published compatible foo 1 was unnecessarily rebuilt: ${PKG_PLAN[*]}"

  echo 'PASS published_incompatible_provider (upper bound forces local build, including earlier skipped selection)'
  )
}

@test "Incomplete recipe and dependency metadata abort planning" {
  (
  local tmp stage
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$REPO_DIR" "$tmp/packages/app"
  touch "$tmp/packages/app/PKGBUILD"
  printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = app\n' \
    >"$tmp/packages/app/.SRCINFO"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"

  pkg::metadata_outputs() {
    printf 'app\n'
    [[ "${METADATA_STAGE:-ok}" != outputs ]] || return 47
  }
  pkg::metadata_provides() {
    if [[ "${METADATA_STAGE:-ok}" == provides ]]; then
      printf 'partial-alias=1\n'
      return 48
    fi
  }
  pkg::metadata_deps() {
    printf 'external>=1\n'
    [[ "${METADATA_STAGE:-ok}" != deps ]] || return 49
  }
  repo::is_dep_satisfied() { return 1; }
  pkg::pacman_can_resolve() { return 0; }
  pkg::build_plan() { touch "$tmp/build-ran"; }

  # Partially successful metadata producers must stop planning rather than
  # letting a truncated list silently reach a package build.
  for stage in outputs provides deps; do
    rm -f -- "$tmp/build-ran"
    if METADATA_STAGE="$stage" pkg::build_selected "$tmp/packages" false app >"$tmp/log" 2>&1; then
      fail "build proceeded after partially failed $stage metadata scan"
    fi
    [[ ! -e "$tmp/build-ran" ]] || fail "build started after failed $stage metadata scan"
    grep -q 'error: unable to' "$tmp/log" ||
      fail "missing error diagnostic for partially failed $stage metadata scan"
  done

  # Check the helper boundaries too: a partial result must never count as
  # a matching output or as a usable versioned virtual provider.
  if METADATA_STAGE=outputs pkg::dir_outputs_name "$tmp/packages/app" app; then
    fail 'partial output metadata was accepted as a matching output'
  else
    [[ "$?" -eq 2 ]] || fail 'output metadata failure status was lost'
  fi
  pkg::resolver_reset
  PKG_PROVIDER_CANDIDATES[partial-alias]="$tmp/packages/app"$'\n'
  repo::version_satisfies() { return 0; }
  if METADATA_STAGE=provides pkg::find_local_provider partial-alias '>=' 1 >"$tmp/log"; then
    fail 'partial provides metadata was accepted as a compatible provider'
  else
    [[ "$?" -eq 2 ]] || fail 'provider metadata failure status was lost'
  fi

  # Valid metadata should still allow the normal build plan to run.
  rm -f -- "$tmp/build-ran"
  METADATA_STAGE=ok pkg::build_selected "$tmp/packages" false app >"$tmp/log" 2>&1 ||
    fail "valid metadata was rejected: $(cat "$tmp/log")"
  [[ -f "$tmp/build-ran" ]] || fail 'valid metadata did not reach the build step'

  # If an incomplete output list starts with an already published package,
  # even a direct skip check must reject it, not mark the recipe satisfied.
  repo::is_dep_satisfied() { return 0; }
  if METADATA_STAGE=outputs pkg::all_outputs_in_repo "$tmp/packages/app" >"$tmp/log" 2>&1; then
    fail 'partial output list incorrectly marked the recipe as published'
  fi
  pkg::resolver_reset
  if METADATA_STAGE=outputs pkg::plan_dir "$tmp/packages/app" >"$tmp/log" 2>&1; then
    fail 'planning continued after incomplete published-output metadata'
  fi
  [[ "${#PKG_PLAN[@]}" -eq 0 ]] || fail 'incomplete output metadata added a recipe to the build plan'

  echo 'PASS planning_metadata_failures (incomplete output, provider and dependency metadata abort planning)'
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

@test "Forced selected dependency builds precede consumers even when older version is published" {
  (
  local tmp packages requirement selection
  local -a requested=()

  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  packages="$tmp/packages"
  export REPO_DIR="$tmp/repo" REPO_DB="$tmp/nonexistent.db"
  mkdir -p "$REPO_DIR" "$packages/libdemo" "$packages/app"
  touch "$packages/libdemo/PKGBUILD" "$packages/app/PKGBUILD"

  # A newer libdemo=2-1 is selected locally, while the repository still
  # satisfies libdemo via the published version 1-1.
  printf 'pkgbase = libdemo\n\tpkgver = 2\n\tpkgrel = 1\npkgname = libdemo\n' \
    >"$packages/libdemo/.SRCINFO"

  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"
  repo::index_reset
  REPO_INDEX_DIR="$REPO_DIR"
  REPO_PACKAGE_VERSION[libdemo]='1-1'
  pkg::pacman_can_resolve() { return 1; }

  # In Ubuntu CI, model just the Arch version comparison used in the
  # versioned case. The planner itself and metadata readers remain real.
  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0
    fi
  }

  # Cover both an unversioned dependency and a lower-bound constraint
  # already satisfied by the *older* published library.
  for requirement in libdemo 'libdemo>=1'; do
    printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = %s\npkgname = app\n' \
      "$requirement" >"$packages/app/.SRCINFO"
    pkg::metadata_cache_reset

    # Force applies only to explicitly requested recipes, not every package
    # whose outputs are available locally.
    pkg::plan_selected "$packages" true app >"$tmp/log" 2>&1 ||
      fail "forcing only app failed ($requirement): $(cat "$tmp/log")"
    [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/app" ]] ||
      fail "forcing app alone unexpectedly rebuilt libdemo ($requirement): ${PKG_PLAN[*]}"

    for selection in 'app libdemo' 'libdemo app'; do
      read -r -a requested <<<"$selection"
      pkg::plan_selected "$packages" true "${requested[@]}" >"$tmp/log" 2>&1 ||
        fail "forced planning failed for $selection ($requirement): $(cat "$tmp/log")"
      [[ "${#PKG_PLAN[@]}" -eq 2 &&
         "${PKG_PLAN[0]}" == "$packages/libdemo" &&
         "${PKG_PLAN[1]}" == "$packages/app" ]] ||
        fail "forced dependency built after its consumer for $selection ($requirement): ${PKG_PLAN[*]}"
    done

    # The same selected library is scheduled for an ordinary build:
    # its newer local version must come before the app in either order.
    for selection in 'app libdemo' 'libdemo app'; do
      read -r -a requested <<<"$selection"
      pkg::plan_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1 ||
        fail "ordinary planning failed for $selection ($requirement): $(cat "$tmp/log")"
      [[ "${#PKG_PLAN[@]}" -eq 2 &&
         "${PKG_PLAN[0]}" == "$packages/libdemo" &&
         "${PKG_PLAN[1]}" == "$packages/app" ]] ||
        fail "ordinary build ordered library after app for $selection ($requirement): ${PKG_PLAN[*]}"
    done

    pkg::plan_selected "$packages" false app >"$tmp/log" 2>&1 ||
      fail "normal planning failed ($requirement): $(cat "$tmp/log")"
    [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/app" ]] ||
      fail "normal planning rebuilt an already-satisfied published dependency: ${PKG_PLAN[*]}"
  done

  # The currently published libdemo=1 satisfies the upper bound, but the
  # explicitly forced libdemo=2 would replace it before the app is built.
  # Reject this selection during planning, regardless of argument order.
  printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = libdemo<2\npkgname = app\n' \
    >"$packages/app/.SRCINFO"
  pkg::metadata_cache_reset

  # Only a forced consumer can still use the compatible published library
  # when no replacement was explicitly selected.
  pkg::plan_selected "$packages" true app >"$tmp/log" 2>&1 ||
    fail "forcing app alone with a published compatible library failed: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/app" ]] ||
    fail "force app alone incorrectly rebuilt libdemo: ${PKG_PLAN[*]}"

  # The public build entrypoint must never reach build_plan on an
  # incompatible selection, even if a dependency was planned first.
  pkg::build_plan() { touch "$tmp/build-started"; }
  for selection in 'app libdemo' 'libdemo app'; do
    read -r -a requested <<<"$selection"
    rm -f "$tmp/build-started"

    if pkg::plan_selected "$packages" true "${requested[@]}" >"$tmp/log" 2>&1; then
      fail "planner accepted incompatible forced replacement for $selection"
    fi
    grep -Fq "forced replacement of 'libdemo'" "$tmp/log" ||
      fail "missing incompatible forced replacement diagnostic for $selection: $(cat "$tmp/log")"

    if pkg::build_selected "$packages" true "${requested[@]}" >"$tmp/log" 2>&1; then
      fail "build entrypoint accepted incompatible forced replacement for $selection"
    fi
    [[ ! -e "$tmp/build-started" ]] ||
      fail "build started before rejecting incompatible replacement for $selection"
  done

  # An ordinary build of the newer local libdemo must also invalidate the
  # older published libdemo=1, before anything is built or published.
  for selection in 'app libdemo' 'libdemo app'; do
    read -r -a requested <<<"$selection"
    rm -f "$tmp/build-started"

    if pkg::plan_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1; then
      fail "ordinary planner accepted incompatible replacement for $selection"
    fi
    grep -Fq "planned replacement of 'libdemo'" "$tmp/log" ||
      fail "missing ordinary replacement diagnostic for $selection: $(cat "$tmp/log")"

    if pkg::build_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1; then
      fail "ordinary build accepted incompatible replacement for $selection"
    fi
    [[ ! -e "$tmp/build-started" ]] ||
      fail "ordinary build started before rejecting incompatible replacement for $selection"
  done

  # The replacement can enter the plan transitively, not just through an
  # explicit selection. Either order must still fail before build_plan.
  mkdir -p "$packages/needsnew"
  touch "$packages/needsnew/PKGBUILD"
  printf 'pkgbase = needsnew\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = libdemo>=2\npkgname = needsnew\n' \
    >"$packages/needsnew/.SRCINFO"
  pkg::metadata_cache_reset

  for selection in 'app needsnew' 'needsnew app'; do
    read -r -a requested <<<"$selection"
    rm -f "$tmp/build-started"
    if pkg::build_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1; then
      fail "transitive incompatible replacement was accepted for $selection"
    fi
    [[ ! -e "$tmp/build-started" ]] ||
      fail "transitive incompatible replacement reached build_plan for $selection"
    grep -Fq "replacement of 'libdemo'" "$tmp/log" ||
      fail "missing transitive replacement diagnostic for $selection: $(cat "$tmp/log")"
  done
  )
}

@test "Final ordering preserves resolved virtual providers across an upgrading dependency" {
  (
  local tmp packages selection
  local -a requested=()

  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  packages="$tmp/source tree"
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$REPO_DIR" "$packages/app" "$packages/provider" "$packages/core"
  touch "$packages/app/PKGBUILD" "$packages/provider/PKGBUILD" "$packages/core/PKGBUILD"

  # The published core=1 satisfies provider's unversioned requirement during
  # initial traversal. A selected local core=2 will nevertheless replace it.
  printf 'pkgbase = core\n\tpkgver = 2\n\tpkgrel = 1\npkgname = core\n' \
    >"$packages/core/.SRCINFO"
  printf 'pkgbase = provider\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = core\npkgname = provider\n\tprovides = virtual-api\n' \
    >"$packages/provider/.SRCINFO"
  printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = virtual-api\npkgname = app\n' \
    >"$packages/app/.SRCINFO"

  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"
  repo::index_reset
  REPO_INDEX_DIR="$REPO_DIR"
  REPO_PACKAGE_VERSION[core]='1-1'
  pkg::pacman_can_resolve() { return 1; }
  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0
    fi
  }

  # When app is selected first, the initial plan is provider, app, core.
  # Finalization must add core -> provider while retaining the previously
  # resolved provides= relationship provider -> app.
  for selection in 'app core' 'core app'; do
    read -r -a requested <<<"$selection"
    pkg::plan_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1 ||
      fail "virtual-provider planning failed for $selection: $(cat "$tmp/log")"
    [[ "${#PKG_PLAN[@]}" -eq 3 &&
       "${PKG_PLAN[0]}" == "$packages/core" &&
       "${PKG_PLAN[1]}" == "$packages/provider" &&
       "${PKG_PLAN[2]}" == "$packages/app" ]] ||
      fail "provider or core incorrectly ordered for $selection: ${PKG_PLAN[*]}"
  done

  # The resolved alias edge should also survive a plain app-only selection.
  pkg::plan_selected "$packages" false app >"$tmp/log" 2>&1 ||
    fail "app-only alias planning failed: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 2 &&
     "${PKG_PLAN[0]}" == "$packages/provider" &&
     "${PKG_PLAN[1]}" == "$packages/app" ]] ||
    fail "app-only alias provider was not planned before consumer: ${PKG_PLAN[*]}"
  )
}

@test "Planned provider replacements cannot reuse changed or removed published aliases" {
  (
  local tmp packages mode selection
  local -a requested=()
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  packages="$tmp/source tree"
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/test.db"
  mkdir -p "$REPO_DIR" "$packages/provider" "$packages/app"
  touch "$REPO_DB" "$packages/provider/PKGBUILD" "$packages/app/PKGBUILD"
  printf 'pkgbase = app\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = virtual-api<2\npkgname = app\n' \
    >"$packages/app/.SRCINFO"

  # Parse the real database record format. The published provider=1 offers
  # virtual-api=1; an optional independent backup is used to verify that
  # removing one owner does not erase aliases from unrelated packages.
  BACKUP_PUBLISHED=false
  bsdtar() {
    case "$1" in
      -tf)
        printf 'provider/desc\n'
        [[ "$BACKUP_PUBLISHED" != true ]] || printf 'backup/desc\n'
        ;;
      -xOf)
        printf '%%NAME%%\nprovider\n%%VERSION%%\n1-1\n%%PROVIDES%%\nvirtual-api=1\n'
        if [[ "$BACKUP_PUBLISHED" == true ]]; then
          printf '%%NAME%%\nbackup\n%%VERSION%%\n1-1\n%%PROVIDES%%\nvirtual-api=1\n'
        fi
        ;;
      *) return 2 ;;
    esac
  }
  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0
    fi
  }
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"
  pkg::pacman_can_resolve() { return 1; }
  pkg::build_plan() { touch "$tmp/build-started"; }

  # With no provider replacement scheduled, the existing published alias
  # remains valid and must not trigger a build of the local provider.
  printf 'pkgbase = provider\n\tpkgver = 2\n\tpkgrel = 1\npkgname = provider\n\tprovides = virtual-api=2\n' \
    >"$packages/provider/.SRCINFO"
  pkg::plan_selected "$packages" false app >"$tmp/log" 2>&1 ||
    fail "published virtual provider was not accepted: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/app" ]] ||
    fail "app-only selection scheduled an unnecessary provider rebuild: ${PKG_PLAN[*]}"

  for mode in version-changed removed renamed; do
    case "$mode" in
      version-changed) provided='virtual-api=2' ;;
      removed) provided='' ;;
      renamed) provided='other-api=1' ;;
    esac
    printf 'pkgbase = provider\n\tpkgver = 2\n\tpkgrel = 1\npkgname = provider\n' \
      >"$packages/provider/.SRCINFO"
    [[ -z "$provided" ]] ||
      printf '\tprovides = %s\n' "$provided" >>"$packages/provider/.SRCINFO"
    pkg::metadata_cache_reset

    for selection in 'app provider' 'provider app'; do
      read -r -a requested <<<"$selection"
      rm -f "$tmp/build-started"
      if pkg::build_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1; then
        fail "ordinary plan accepted $mode published-alias replacement ($selection)"
      fi
      grep -Fq "planned replacement removes the published provider for 'virtual-api<2'" "$tmp/log" ||
        fail "missing obsolete alias diagnostic for $mode ($selection): $(cat "$tmp/log")"
      [[ ! -e "$tmp/build-started" ]] ||
        fail "build started before rejecting $mode alias ($selection)"
    done
  done

  # A replacement still offering the compatible virtual-api=1 is safe,
  # but it must be built before the app that relies on the new provider.
  printf 'pkgbase = provider\n\tpkgver = 2\n\tpkgrel = 1\npkgname = provider\n\tprovides = virtual-api=1\n' \
    >"$packages/provider/.SRCINFO"
  pkg::metadata_cache_reset
  for selection in 'app provider' 'provider app'; do
    read -r -a requested <<<"$selection"
    pkg::plan_selected "$packages" false "${requested[@]}" >"$tmp/log" 2>&1 ||
      fail "compatible virtual replacement failed for $selection: $(cat "$tmp/log")"
    [[ "${#PKG_PLAN[@]}" -eq 2 &&
       "${PKG_PLAN[0]}" == "$packages/provider" &&
       "${PKG_PLAN[1]}" == "$packages/app" ]] ||
      fail "compatible virtual provider was not ordered first: ${PKG_PLAN[*]}"
  done

  # A separate published owner of virtual-api=1 survives the replacement,
  # so removing the alias from provider must not cause a false rejection.
  BACKUP_PUBLISHED=true
  repo::index_reset
  printf 'pkgbase = provider\n\tpkgver = 2\n\tpkgrel = 1\npkgname = provider\n' \
    >"$packages/provider/.SRCINFO"
  pkg::metadata_cache_reset
  pkg::plan_selected "$packages" false app provider >"$tmp/log" 2>&1 ||
    fail "independent published virtual provider was discarded: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 2 ]] ||
    fail "unrelated published backup caused extra builds: ${PKG_PLAN[*]}"
  )
}

@test "Split-package internal version dependencies reject incompatible published replacements" {
  (
  local tmp package
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  package="$tmp/packages/split-demo"
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  mkdir -p "$package" "$REPO_DIR"
  touch "$package/PKGBUILD"

  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"
  repo::index_reset
  REPO_INDEX_DIR="$REPO_DIR"
  REPO_PACKAGE_VERSION[libdemo]='1-1'
  pkg::pacman_can_resolve() { return 1; }
  pkg::build_plan() { touch "$tmp/build-started"; }
  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0
    fi
  }

  # A split recipe publishes libdemo=2 and app=2 in one build. An old
  # published libdemo=1 must not satisfy app's libdemo<2 requirement.
  printf 'pkgbase = split-demo\n\tpkgver = 2\n\tpkgrel = 1\npkgname = libdemo\npkgname = app\n\tdepends = libdemo<2\n' \
    >"$package/.SRCINFO"
  for force in false true; do
    rm -f -- "$tmp/build-started"
    if pkg::build_selected "$tmp/packages" "$force" split-demo >"$tmp/log" 2>&1; then
      fail "split recipe accepted an incompatible internal version (force=$force)"
    fi
    grep -Fq "split-package output 'libdemo' (2-1) is incompatible" "$tmp/log" ||
      fail "missing split output version diagnostic: $(cat "$tmp/log")"
    [[ ! -e "$tmp/build-started" ]] ||
      fail "build started despite incompatible split output (force=$force)"
  done

  # A version constraint satisfied by the local split-package output is
  # allowed; the same recipe is scheduled exactly once.
  printf 'pkgbase = split-demo\n\tpkgver = 2\n\tpkgrel = 1\npkgname = libdemo\npkgname = app\n\tdepends = libdemo>=2\n' \
    >"$package/.SRCINFO"
  pkg::metadata_cache_reset
  pkg::plan_selected "$tmp/packages" false split-demo >"$tmp/log" 2>&1 ||
    fail "compatible split recipe was rejected: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$package" ]] ||
    fail "compatible split recipe generated wrong plan: ${PKG_PLAN[*]}"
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

@test "Virtual providers satisfy dependencies but cannot skip publication of real package outputs" {
  (
  local tmp packages mode
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/missing.db"
  packages="$tmp/packages"
  mkdir -p "$REPO_DIR" "$packages/browser" "$packages/consumer"
  touch "$packages/browser/PKGBUILD" "$packages/consumer/PKGBUILD"
  printf 'pkgbase = browser\n\tpkgver = 2\n\tpkgrel = 1\npkgname = browser\n' \
    >"$packages/browser/.SRCINFO"
  printf 'pkgbase = consumer\n\tpkgver = 1\n\tpkgrel = 1\n\tdepends = browser>=2\npkgname = consumer\n' \
    >"$packages/consumer/.SRCINFO"

  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
  source "$root/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
  source "$root/tests/fixtures/bash-planner.sh"

  vercmp() {
    local a="${1%%-*}" b="${2%%-*}"
    [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 47
    if (( a < b )); then printf '%s\n' -1
    elif (( a > b )); then printf '%s\n' 1
    else printf '%s\n' 0
    fi
  }

  for mode in alias-only older current newer; do
    repo::index_reset
    REPO_INDEX_DIR="$REPO_DIR"
    REPO_PACKAGE_VERSION[legacy-browser]='3-1'
    REPO_PROVIDE_PRESENT[browser]=1
    REPO_PROVIDE_VERSIONS[browser]=3
    REPO_PROVIDE_OWNERS[browser]=$'legacy-browser\t3\n'
    case "$mode" in
      older) REPO_PACKAGE_VERSION[browser]='1-1' ;;
      current) REPO_PACKAGE_VERSION[browser]='2-1' ;;
      newer) REPO_PACKAGE_VERSION[browser]='3-1' ;;
    esac

    repo::is_dep_satisfied "$REPO_DIR" browser '>=' 2 ||
      fail "virtual provider no longer satisfies dependencies ($mode)"
    pkg::plan_selected "$packages" false browser >"$tmp/log" 2>&1 ||
      fail "browser planning failed ($mode): $(cat "$tmp/log")"
    case "$mode" in
      alias-only|older)
        [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/browser" ]] ||
          fail "virtual provider incorrectly skipped real browser output ($mode)"
        ;;
      current|newer)
        [[ "${#PKG_PLAN[@]}" -eq 0 ]] ||
          fail "published browser was unnecessarily rebuilt ($mode)"
        ;;
    esac
    pkg::plan_selected "$packages" false consumer >"$tmp/log" 2>&1 ||
      fail "consumer planning failed ($mode): $(cat "$tmp/log")"
    [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/consumer" ]] ||
      fail "virtual dependency unexpectedly forced browser to build ($mode)"
  done

  # Split recipes must publish every actual output, not just an alias.
  printf 'pkgbase = browser\n\tpkgver = 2\n\tpkgrel = 1\npkgname = browser\npkgname = browser-tools\n' \
    >"$packages/browser/.SRCINFO"
  pkg::metadata_cache_reset
  REPO_PROVIDE_PRESENT[browser-tools]=1
  REPO_PROVIDE_VERSIONS[browser-tools]=3
  REPO_PROVIDE_OWNERS[browser-tools]=$'legacy-browser\t3\n'
  pkg::plan_selected "$packages" false browser >"$tmp/log" 2>&1 ||
    fail "split recipe planning failed: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 1 && "${PKG_PLAN[0]}" == "$packages/browser" ]] ||
    fail 'virtual provider incorrectly skipped missing split output'
  REPO_PACKAGE_VERSION[browser-tools]='2-1'
  pkg::plan_selected "$packages" false browser >"$tmp/log" 2>&1 ||
    fail "published split recipe planning failed: $(cat "$tmp/log")"
  [[ "${#PKG_PLAN[@]}" -eq 0 ]] || fail 'fully published split recipe was rebuilt'
  )
}
