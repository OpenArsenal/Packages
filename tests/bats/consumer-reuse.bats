#!/usr/bin/env bats

setup() {
  bats_require_minimum_version 1.5.0
  load 'test_helper/common'
  bats_repo_setup
  toolkit="$BATS_TEST_TMPDIR/fixture-toolkit"
  bats_task_toolkit "$toolkit"
  # The fake planner interpreter in this Ubuntu fixture cannot load pyalpm.
  # Replay its Bash publication contract here. test_repo_lock.py exercises
  # the leased workers and nested mise calls against independent consumers.
  local reference="$root/tests/fixtures/phase7-repo/.mise"
  cp "$reference/tasks/repo/"{update,clean,prune} "$toolkit/.mise/tasks/repo/"
  cp "$reference/lib/pkg/"{metadata,build}.sh "$toolkit/.mise/lib/pkg/"
  cp "$reference/lib/repo/"*.sh "$toolkit/.mise/lib/repo/"
  cp "$reference/lib/"{pkg,repo}.sh "$toolkit/.mise/lib/"
  printf '\nsource "$task_lib_dir/repo.sh"\n' >>"$toolkit/.mise/lib/pkg.sh"
  export MISE_TRUSTED_CONFIG_PATHS="$BATS_TEST_TMPDIR"
  export MISE_CONFIG_DIR="$BATS_TEST_TMPDIR/mise-config"
  export MISE_CACHE_DIR="$BATS_TEST_TMPDIR/mise-cache"
  unset PKGBUILDS_ROOT PACKAGES_DIR PACKAGES_FILE REPO_NAME REPO_BASE REPO_ARCH REPO_DIR REPO_DB
  unset REPO_SIG_LEVEL CHROOT_NAME CHROOT_BASE CHROOT_DIR CHROOT_PACMAN_CONF PKGDEST PACKAGER
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
  mkdir -p "$BATS_TEST_TMPDIR/bin"

  cat >"$BATS_TEST_TMPDIR/bin/native-mock" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
tool="${0##*/}"
pause_at() {
  local stage="$1" i
  touch "$FIXTURE_LOG.$stage-held"
  for ((i = 0; i < 3000; i++)); do
    [[ ! -e "$FIXTURE_LOG.$stage-release" ]] || return 0
    sleep .02
  done
  return 90
}
case "$tool" in
  makechrootpkg)
    [[ "$PWD" == "$PACKAGES_DIR/demo" && "$PKGDEST" == "$REPO_DIR" && "$LOGDEST" == "$PWD/logs" ]]
    [[ "$1" == -r && "$2" == "$CHROOT_DIR" && "$*" == *"--cleanbuild" ]]
    printf 'build\n' >>"$FIXTURE_LOG"
    touch "$REPO_DIR/demo-1-1-any.pkg.tar.zst"
    ;;
  pkgctl)
    [[ "$#" == 4 && "$1 $2 $3" == 'version check --json' && "$4" == "$PACKAGES_DIR/demo" ]]
    printf '[]\n'
    ;;
  repo-add)
    [[ "${1:-}" != --help ]] || exit 0
    [[ "$#" == 2 && "$1" == "$REPO_DB" && "$2" == "$REPO_DIR/demo-1-1-any.pkg.tar.zst" ]]
    printf 'publish\n' >>"$FIXTURE_LOG"
    [[ "${FAIL_ADD:-0}" == 0 ]] || exit 42
    if [[ "${HOLD_MAINTENANCE:-0}" == 1 ]]; then
      pause_at publish
    fi
    touch "$REPO_DB"
    ;;
  bsdtar)
    [[ "$2" == "$REPO_DB" ]]
    printf 'inspect\n' >>"$FIXTURE_LOG"
    printf '%s inspect\n' "$REPO_NAME" >>"$REPO_BASE/lock-order.log"
    case "$1" in
      -tf) printf 'demo-1-1/desc\n' ;;
      -xOf) printf '%%NAME%%\ndemo\n%%VERSION%%\n1-1\n%%FILENAME%%\ndemo-1-1-any.pkg.tar.zst\n' ;;
      *) exit 91 ;;
    esac
    ;;
  pacman-conf)
    [[ "$*" == DBPath && "$FIXTURE_DBPATH" == "$BATS_TEST_TMPDIR/"* ]]
    printf '%s\n' "$FIXTURE_DBPATH"
    ;;
  pacman)
    case "$1" in
      -Qp)
        [[ "$3" == "$REPO_DIR/demo-1-1-any.pkg.tar.zst" || "$3" == ./demo-1-1-any.pkg.tar.zst ]]
        printf 'demo 1-1\n'
        ;;
      -Sy)
        [[ "$*" == '-Sy --noconfirm' && ! -e "$FIXTURE_DBPATH/sync/$REPO_NAME.db" ]]
        printf 'sync\n' >>"$FIXTURE_LOG"
        printf '%s sync\n' "$REPO_NAME" >>"$REPO_BASE/lock-order.log"
        ;;
      *) exit 92 ;;
    esac
    ;;
  paccache)
    [[ "$*" == "-d -v -c $REPO_DIR -k 2" ]]
    printf 'prune\n' >>"$FIXTURE_LOG"
    touch "$FIXTURE_LOG.pruned"
    ;;
  vercmp)
    [[ "$1" == "$2" ]]
    printf '0\n'
    ;;
  sudo)
    [[ "${1:-}" == rm || "${1:-}" == pacman ]] || exit 93
    exec "$@"
    ;;
  *)
    printf 'unexpected native command: %s\n' "$tool" >>"$FIXTURE_LOG"
    exit 94
    ;;
esac
MOCK
  chmod +x "$BATS_TEST_TMPDIR/bin/native-mock"
  local tool
  for tool in makechrootpkg pkgctl repo-add bsdtar pacman-conf pacman paccache sudo \
    arch-nspawn findmnt install makepkg mkarchroot repo-remove vercmp; do
    ln -s native-mock "$BATS_TEST_TMPDIR/bin/$tool"
  done
}

consumer() {
  local checkout="$1" name="$2" resources="$3" lock="$4"
  local recipes="$checkout/recipe sources"
  mkdir -p "$recipes/demo" "$resources/archives" "$resources/build-root/root/etc" "$resources/host-db/sync"
  git init --quiet "$checkout"
  printf 'pkgname=demo\n' >"$recipes/demo/PKGBUILD"
  printf 'pkgbase = demo\npkgver = 1\npkgrel = 1\npkgname = demo\n' >"$recipes/demo/.SRCINFO"
  printf '[demo]\nsource = "regex"\n' >"$recipes/demo/.nvchecker.toml"
  printf 'demo\n' >"$checkout/requested recipes.txt"
  printf '[%s]\nSigLevel = Required TrustedOnly\nServer = file://%s/archives\n' "$name" "$resources" \
    >"$resources/build-root/root/etc/pacman.conf"
  cat >"$checkout/mise.toml" <<EOF
min_version = "2026.11.14"

[task_config]
includes = ["$toolkit/.mise/tasks"]
excludes = ["$toolkit/.mise/tasks/check-installed"]

[env]
PKGBUILDS_ROOT = "$checkout"
PACKAGES_DIR = "$recipes"
PACKAGES_FILE = "$checkout/requested recipes.txt"
REPO_NAME = "$name"
REPO_BASE = "$resources"
REPO_DIR = "$resources/archives"
REPO_DB = "$resources/archives/repository.db"
REPO_SIG_LEVEL = "Required TrustedOnly"
CHROOT_BASE = "$resources"
CHROOT_DIR = "$resources/build-root"
FIXTURE_DBPATH = "$resources/host-db"
FIXTURE_LOG = "$checkout/calls"

[vars]
packaging_state_lock = "$lock"
EOF
}

@test "An independent consumer uses its own data and policy with the shared mise task files" {
  local checkout="$BATS_TEST_TMPDIR/consumer checkout" resources="$BATS_TEST_TMPDIR/disposable"
  consumer "$checkout" separate-repo "$resources" separate-lock
  cd "$checkout"
  run --separate-stderr mise run repo:config
  [[ "$status" == 0 && "$output" == "[separate-repo]"$'\nSigLevel = Required TrustedOnly\n'"Server = file://$resources/archives" ]] ||
    fail "incorrect consumer stanza: $output $stderr"
  [[ ! -e "$checkout/.mise" ]] || fail 'fixture must not have a copy of the toolkit'

  run --separate-stderr mise run pkg:plan
  [[ "$status" == 0 && "$output" == $'demo\t'"$checkout/recipe sources/demo" ]] || fail "$output $stderr"
  run --separate-stderr mise run update --json
  # This stdlib-only fixture has a fake planner interpreter. Native CI
  # exercises the successful update alias against a leased toolkit checkout.
  [[ "$status" == 1 && -z "$output" && "$stderr" == *'incomplete provisioning'* ]] || fail "$output $stderr"

  cd "$checkout/recipe sources"
  run --separate-stderr mise run pkg:plan ./demo
  [[ "$status" == 0 && "$output" == $'demo\t'"$checkout/recipe sources/demo" ]] || fail "$output $stderr"
  cd demo
  touch "$resources/host-db/sync/separate-repo.db"
  run --separate-stderr mise run pkg:build
  [[ "$status" == 0 ]] || fail "consumer build failed: $output $stderr"
  [[ "$(cat "$checkout/calls")" == $'build\npublish\nsync' && -d logs ]] || fail 'unexpected build side effects'
  [[ -f "$resources/archives/demo-1-1-any.pkg.tar.zst" && ! -e "$resources/host-db/sync/separate-repo.db" ]] ||
    fail 'build did not publish and refresh its own resources'

  : >"$checkout/calls"
  run --separate-stderr mise run pkg:build-selected
  [[ "$status" == 0 && "$output" == 'No packages need building.' && "$(cat "$checkout/calls")" == inspect* ]] ||
    fail "unexpected saved-selection result: $output $stderr"
  : >"$checkout/calls"
  run --separate-stderr mise run repo:update --dry-run
  [[ "$status" == 0 && "$output" == "$resources/archives/demo-1-1-any.pkg.tar.zst" && ! -s "$checkout/calls" ]] ||
    fail "preview wrote or used the wrong repo: $output $stderr"
  run env FAIL_ADD=1 mise run repo:maintain
  [[ "$status" == 42 && "$(cat "$checkout/calls")" == publish ]] ||
    fail "maintenance did not stop after publication failed: $output"

  # A catalog include supplies neither the OpenArsenal profile nor a signature default.
  cd "$checkout"
  cp mise.toml original.toml
  sed -i '/^REPO_SIG_LEVEL = /d' mise.toml
  run --separate-stderr mise run repo:config
  [[ "$status" != 0 && -z "$output" && "$stderr" == *'REPO_SIG_LEVEL not set'* ]] || fail "$output $stderr"
  cp original.toml mise.toml
  sed -i '/^REPO_DIR = /d' mise.toml
  run --separate-stderr mise run repo:config
  [[ "$status" != 0 && -z "$output" && "$stderr" == *'REPO_DIR not set'* ]] || fail "$output $stderr"
  mv original.toml mise.toml

  sed -i '/^packaging_state_lock = /d' mise.toml
  for key in missing '' 'invalid,lock'; do
    if [[ "$key" != missing ]]; then
      sed -i '/^packaging_state_lock = /d' mise.toml
      printf 'packaging_state_lock = "%s"\n' "$key" >>mise.toml
    fi
    run mise run repo:maintain
    [[ "$status" != 0 && "$output" == *lock* && "$(cat "$checkout/calls")" == publish ]] ||
      fail "maintenance failed to close on lock '$key': $output"
    run mise run repo:update
    [[ "$status" != 0 && "$output" == *lock* && "$(cat "$checkout/calls")" == publish ]] ||
      fail "file task failed to close on lock '$key': $output"
  done
}

wait_for_file() {
  local file="$1" process="$2" log="$3" attempts="${4:-300}" i
  for ((i = 0; i < attempts; i++)); do
    [[ ! -e "$file" ]] || return 0
    kill -0 "$process" 2>/dev/null || fail "task stopped: $(cat "$log")"
    sleep .03
  done
  fail "task did not reach $file: $(cat "$log")"
}

@test "Included tasks serialize overlapping resources across repositories without blocking disjoint resources" {
  (
  local tmp="$BATS_TEST_TMPDIR" shared="$BATS_TEST_TMPDIR/shared" disjoint="$BATS_TEST_TMPDIR/disjoint"
  local writer='' waiter='' independent='' i
  trap 'touch "$tmp/owner/calls.publish-release"; for child in "$writer" "$waiter" "$independent"; do if [[ -n "$child" ]]; then wait "$child" || true; fi; done' EXIT
  consumer "$tmp/owner" owner-repo "$shared" shared-domain
  consumer "$tmp/overlap" overlap-repo "$shared" shared-domain
  consumer "$tmp/independent" independent-repo "$disjoint" independent-domain
  for resources in "$shared" "$disjoint"; do
    touch "$resources/archives/demo-1-1-any.pkg.tar.zst" "$resources/archives/repository.db"
  done

  (cd "$tmp/owner" && HOLD_MAINTENANCE=1 exec timeout -k 2s 180s mise run repo:maintain) >"$tmp/writer.log" 2>&1 & writer=$!
  wait_for_file "$tmp/owner/calls.publish-held" "$writer" "$tmp/writer.log"
  (cd "$tmp/overlap" && exec timeout -k 2s 180s mise run repo:prune --dry-run) >"$tmp/waiter.log" 2>&1 & waiter=$!
  for ((i = 0; i < 300; i++)); do
    grep -q 'waiting for lock shared-domain' "$tmp/waiter.log" && break
    [[ ! -e "$tmp/overlap/calls" ]] || fail 'overlapping consumer inspected during publication'
    kill -0 "$waiter" 2>/dev/null || fail "waiting task stopped: $(cat "$tmp/waiter.log")"
    sleep .03
  done
  grep -q 'waiting for lock shared-domain' "$tmp/waiter.log" || fail 'overlapping consumer never waited'
  (cd "$tmp/independent" && exec timeout -k 2s 180s mise run repo:prune --dry-run) >"$tmp/independent.log" 2>&1 & independent=$!
  wait_for_file "$tmp/independent/calls.pruned" "$independent" "$tmp/independent.log"
  [[ "$(cat "$tmp/independent/calls")" == $'inspect\ninspect\nprune' ]] || fail 'independent resource was not inspected'

  touch "$tmp/owner/calls.publish-release"
  wait "$writer" || fail "maintenance failed: $(cat "$tmp/writer.log")"
  writer=''
  wait "$waiter" || fail "overlapping preview failed: $(cat "$tmp/waiter.log")"
  waiter=''
  wait "$independent" || fail "independent preview failed: $(cat "$tmp/independent.log")"
  independent=''
  [[ "$(cat "$tmp/owner/calls")" == $'publish\ninspect\ninspect\ninspect\ninspect\nprune\nsync' ]] ||
    fail "maintenance order changed: $(cat "$tmp/owner/calls")"
  [[ "$(cat "$tmp/overlap/calls")" == $'inspect\ninspect\nprune' ]] || fail 'waiting consumer did not resume'
  [[ "$(tail -3 "$shared/lock-order.log")" == $'owner-repo sync\noverlap-repo inspect\noverlap-repo inspect' ]] ||
    fail "maintenance lost its lock before the last stage: $(cat "$shared/lock-order.log")"
  )
}

@test "A waiting plan sees publication finish and disjoint plans do not wait" {
  (
  local tmp="$BATS_TEST_TMPDIR" shared="$BATS_TEST_TMPDIR/shared" disjoint="$BATS_TEST_TMPDIR/disjoint"
  local writer='' waiter='' i
  trap 'touch "$tmp/owner/calls.publish-release"; for child in "$writer" "$waiter"; do if [[ -n "$child" ]]; then wait "$child" || true; fi; done' EXIT
  consumer "$tmp/owner" shared-repo "$shared" shared-domain
  consumer "$tmp/waiter" shared-repo "$shared" shared-domain
  consumer "$tmp/independent" other-repo "$disjoint" other-domain

  (cd "$tmp/owner" && HOLD_MAINTENANCE=1 exec timeout -k 2s 180s mise run pkg:build demo) \
    >"$tmp/writer.log" 2>&1 & writer=$!
  # The builder reaches publication only after two nested mise invocations.
  wait_for_file "$tmp/owner/calls.publish-held" "$writer" "$tmp/writer.log" 1800
  (cd "$tmp/waiter" && exec timeout -k 2s 180s mise run pkg:plan) \
    >"$tmp/waiter.out" 2>"$tmp/waiter.err" & waiter=$!
  for ((i = 0; i < 300; i++)); do
    grep -q 'waiting for lock shared-domain' "$tmp/waiter.err" && break
    kill -0 "$waiter" 2>/dev/null || fail "plan stopped: $(cat "$tmp/waiter.err")"
    sleep .03
  done
  grep -q 'waiting for lock shared-domain' "$tmp/waiter.err" || fail 'plan never waited for publication'
  [[ ! -e "$tmp/waiter/calls" && ! -s "$tmp/waiter.out" ]] || fail 'plan inspected before publication'

  cd "$tmp/independent"
  run --separate-stderr timeout 40s mise run pkg:plan
  [[ "$status" == 0 && "$output" == $'demo\t'"$tmp/independent/recipe sources/demo" ]] || fail "$output $stderr"
  touch "$tmp/owner/calls.publish-release"
  wait "$writer" || fail "$(cat "$tmp/writer.log")"
  writer=''
  wait "$waiter" || fail "$(cat "$tmp/waiter.err")"
  waiter=''
  [[ ! -s "$tmp/waiter.out" && "$(cat "$tmp/waiter/calls")" == $'inspect\ninspect' ]]
  [[ "$(tail -3 "$shared/lock-order.log")" == $'shared-repo sync\nshared-repo inspect\nshared-repo inspect' ]]
  )
}
