#!/usr/bin/env bats
# Integration checks for destructive tasks and their fail-safe boundaries.

setup() {
  load 'test_helper/common'
  bats_repo_setup
}

@test "Chroot deletion rejects unsafe paths and permits only a direct child of the configured base" {
  (
  local tmp invalid
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/base/build" "$tmp/outside"
  ln -s "$tmp/outside" "$tmp/base/escape"
  export CHROOT_BASE="$tmp/base" CHROOT_DIR="$tmp/base/build"

  local reference
  reference="$(bats_build_reference)"
  source "$reference/.mise/lib/task.sh"
  source "$reference/.mise/lib/chroot.sh"

  findmnt() {
    [[ "$*" == '--list --raw --noheadings --output TARGET' ]] || return 76
    case "${MOUNT_MODE:-ok}" in
      fail) printf '/\n'; return 47 ;;
      empty) return 0 ;;
      target) printf '/\n%s\n' "$tmp/base/build" ;;
      nested) printf '/\n%s\\x20data\n' "$tmp/base/build/mounted" ;;
      ok) printf '/\n%s\n' "$tmp/base/build-other/mount" ;;
    esac
  }

  # Only permit fixture deletion, even if a safety check regresses.
  task::run_root() {
    printf '%s\n' "$*" >>"$tmp/root-called"
    [[ "$*" == "rm -rf --one-file-system -- $tmp/base/build" ]] || return 77
    rm -rf -- "$tmp/base/build"
  }

  for invalid in / . "$tmp/base" "$tmp/outside/build" "$tmp/base/../outside/build" "$tmp/base/escape/build"; do
    rm -f "$tmp/root-called"
    if CHROOT_DIR="$invalid" chroot::destroy >"$tmp/log" 2>&1; then
      fail "unsafe chroot path was accepted: $invalid"
    fi
    [[ ! -e "$tmp/root-called" && -d "$tmp/base/build" ]] ||
      fail "unsafe chroot path reached root deletion: $invalid"
  done

  rm -f "$tmp/root-called"
  if CHROOT_BASE=/ CHROOT_DIR="$tmp/base/build" chroot::destroy >"$tmp/log" 2>&1; then
    fail 'chroot deletion accepted a root-level base'
  fi
  [[ ! -e "$tmp/root-called" && -d "$tmp/base/build" ]] ||
    fail 'root-level base reached root deletion'

  for mode in fail empty target nested; do
    if MOUNT_MODE="$mode" chroot::destroy >"$tmp/log" 2>&1; then
      fail "chroot deletion accepted mount condition: $mode"
    fi
    [[ ! -e "$tmp/root-called" ]] || fail "mount condition $mode reached root deletion"
  done
  for repo in "$tmp/base" "$tmp/base/build" "$tmp/base/build/published"; do
    if REPO_DIR="$repo" chroot::destroy >"$tmp/log" 2>&1; then
      fail "chroot deletion accepted overlapping repo: $repo"
    fi
  done
  if REPO_DB="$tmp/base/build/published.db" chroot::destroy >"$tmp/log" 2>&1; then
    fail 'chroot deletion accepted an overlapping database'
  fi
  [[ ! -e "$tmp/root-called" ]] || fail 'published data overlap reached root deletion'

  chroot::destroy || fail 'safe direct-child chroot deletion failed'
  [[ ! -e "$tmp/base/build" ]] || fail 'safe chroot deletion left the build directory'
  [[ "$(cat "$tmp/root-called")" == "rm -rf --one-file-system -- $tmp/base/build" ]] ||
    fail 'safe chroot deletion targeted the wrong path'
  )
}

@test "Chroot provisioning does not run privileged commands if mount inspection fails" {
  (
  local tmp mode
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  export CHROOT_DIR="$tmp/not-created/build"
  local reference
  reference="$(bats_build_reference)"
  source "$reference/.mise/lib/task.sh"
  source "$reference/.mise/lib/chroot.sh"
  findmnt() {
    [[ "$*" == "--noheadings --output OPTIONS --target $tmp" ]] || return 77
    case "$mode" in
      fail) printf 'rw\n'; return 47 ;;
      empty) return 0 ;;
      nosuid) printf 'rw,nosuid,nodev\n' ;;
    esac
  }
  task::run_root() { touch "$tmp/root-called"; return 78; }
  for mode in fail empty nosuid; do
    if chroot::create >"$tmp/log" 2>&1; then
      fail "chroot provisioning accepted mount condition: $mode"
    fi
    [[ ! -e "$tmp/root-called" && ! -e "$CHROOT_DIR" ]] || fail "mount condition $mode reached provisioning"
  done
  )
}

@test "AUR import preserves an existing recipe until a valid replacement is staged" {
  (
  local tmp target
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/packages/demo"
  export PKGBUILDS_ROOT="$root" PACKAGES_DIR="$tmp/packages" TEST_TMP="$tmp"
  export PATH="$tmp/bin:$PATH" usage_packages="'demo'" usage_source=auto usage_force=true
  target="$PACKAGES_DIR/demo"
  printf 'original recipe\n' >"$target/PKGBUILD"

  cat >"$tmp/bin/git" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" == clone && "$2" == --depth && "$3" == 1 && "$4" == -- ]] || exit 90
url="$5"
target="$6"
printf '%s\n' "$url" >>"$TEST_TMP/git-called"
mkdir -p "$target"
case "${GIT_MODE:-ok}" in
  fail)
    printf 'partial recipe\n' >"$target/PKGBUILD"
    exit 47
    ;;
  no-recipe)
    printf 'not a recipe\n' >"$target/README"
    exit 0
    ;;
  fallback)
    if [[ "$url" == https://aur.archlinux.org/* ]]; then
      printf 'partial recipe\n' >"$target/PKGBUILD"
      exit 48
    fi
    ;;
esac
printf 'pkgname=demo\npkgver=2\n' >"$target/PKGBUILD"
mkdir -p "$target/.git"
MOCK
  chmod +x "$tmp/bin/git"

  if usage_packages='"unterminated' "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1; then
    fail 'import accepted malformed serialized arguments'
  fi
  [[ ! -e "$tmp/git-called" ]] || fail 'malformed arguments reached Git'

  rm -f "$tmp/git-called"
  if GIT_MODE=ok usage_force=false "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1; then
    fail 'import overwrote existing recipe without --force'
  fi
  [[ ! -e "$tmp/git-called" && "$(cat "$target/PKGBUILD")" == 'original recipe' ]] ||
    fail 'import attempted clone or modified recipe without --force'

  local mode
  for mode in fail no-recipe; do
    if GIT_MODE="$mode" "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1; then
      fail "import accepted a $mode staging result"
    fi
    [[ "$(cat "$target/PKGBUILD")" == 'original recipe' ]] ||
      fail "import lost original recipe after $mode"
  done

  cat >"$tmp/bin/mv" <<'MOCK'
#!/usr/bin/env bash
source_path="${@: -2:1}"
if [[ "$1" == -nT ]]; then
  if [[ "$source_path" == */.import.* ]] || [[ "${MOVE_MODE:-}" == restore-fails ]]; then exit 48; fi
fi
exec /usr/bin/mv "$@"
MOCK
  chmod +x "$tmp/bin/mv"
  if MOVE_MODE=install-fails "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1; then
    fail 'failed install was reported as success'
  fi
  [[ "$(cat "$target/PKGBUILD")" == 'original recipe' ]] || fail 'failed install did not restore original'
  if MOVE_MODE=restore-fails "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1; then
    fail 'failed restore was reported as success'
  fi
  local recovery=("$PACKAGES_DIR"/.import-backup.*/original)
  [[ "$(cat "${recovery[0]}/PKGBUILD")" == 'original recipe' ]] || fail 'failed restore discarded original'
  grep -Fq "${recovery[0]}" "$tmp/log" || fail 'recovery path was not reported'
  /usr/bin/mv -T -- "${recovery[0]}" "$target"
  rmdir -- "${recovery[0]%/*}"
  rm -- "$tmp/bin/mv"

  GIT_MODE=fallback "$root/.mise/tasks/aur/import" >"$tmp/log" 2>&1 ||
    fail "AUR-to-Arch fallback did not import a valid recipe: $(cat "$tmp/log")"
  [[ "$(cat "$target/PKGBUILD")" == $'pkgname=demo\npkgver=2' ]] ||
    fail 'valid clone did not replace the prior recipe'
  [[ ! -e "$target/.git" ]] || fail 'import retained transient Git metadata'
  [[ -z "$(find "$PACKAGES_DIR" -maxdepth 1 -name '.import.*' -print)" ]] ||
    fail 'import left a staging directory behind'

  rm -f -- "$tmp/git-called"
  local url="https://example.invalid/it's-a-fixture/quoted.git"
  (cd "$root" && mise run aur:import --source aur -- "$url" second) >"$tmp/log" 2>&1 ||
    fail "mise import failed: $(cat "$tmp/log")"
  [[ "$(cat "$tmp/git-called")" == "$(printf '%s\n' "$url" 'https://aur.archlinux.org/second.git')" ]] ||
    fail 'mise import lost a quoted argument boundary'
  )
}

@test "Doctor checks jq and timeout before declaring the host ready" {
  (
  local tmp tool
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin"
  export PKGBUILDS_ROOT="$root"

  # All other doctor requirements are mocked as available. The only missing
  # commands are jq and timeout, both used by check-installed.
  for tool in arch-nspawn bash bsdtar curl findmnt git gpg makechrootpkg makepkg \
    mkarchroot nvchecker paccache pacman pacman-conf pkgctl python3 repo-add \
    repo-remove updpkgsums vercmp sudo; do
    ln -s /bin/true "$tmp/bin/$tool"
  done
  ln -s "$(command -v dirname)" "$tmp/bin/dirname"

  if PATH="$tmp/bin" /bin/bash "$root/.mise/tasks/doctor" >"$tmp/log" 2>&1; then
    fail 'doctor reported OK without jq or timeout'
  fi
  grep -Fxq 'Missing: jq' "$tmp/log" ||
    fail 'doctor omitted jq from its required-tool check'
  grep -Fxq 'Missing: timeout' "$tmp/log" ||
    fail 'doctor omitted timeout from its required-tool check'
  if grep -Fxq 'OK' "$tmp/log"; then
    fail 'doctor emitted an OK readiness signal despite missing tools'
  fi

  ln -s /bin/true "$tmp/bin/jq"
  ln -s /bin/true "$tmp/bin/timeout"
  PATH="$tmp/bin" /bin/bash "$root/.mise/tasks/doctor" >"$tmp/log" 2>&1 ||
    fail "doctor rejected a complete toolchain: $(cat "$tmp/log")"
  [[ "$(cat "$tmp/log")" == OK ]] ||
    fail 'doctor did not report a healthy toolchain'
  )
}

@test "doctor Python mode fails without provisioning or using the active consumer environment" {
  local toolkit="$BATS_TEST_TMPDIR/toolkit" consumer="$BATS_TEST_TMPDIR/consumer"
  mkdir -p "$toolkit/.mise/tasks" "$toolkit/.mise/lib" "$consumer/.venv/bin"
  cp "$root/.mise/tasks/doctor" "$toolkit/.mise/tasks/"
  cp "$root/.mise/lib/"{task.sh,python-env.sh} "$toolkit/.mise/lib/"
  printf '#!/bin/bash\ntouch "${VIRTUAL_ENV}/called"\n' >"$consumer/.venv/bin/python"
  cp "$consumer/.venv/bin/"{python,uv}
  chmod +x "$consumer/.venv/bin/"{python,uv}

  cd "$consumer"
  run env VIRTUAL_ENV="$consumer/.venv" PATH="$consumer/.venv/bin:$PATH" usage_python=true "$toolkit/.mise/tasks/doctor"
  [[ "$status" == 1 && "$output" == *'Python environment not ready'* ]] || fail "$output"
  [[ ! -e "$toolkit/.venv" && ! -e "$consumer/.venv/called" ]] || fail 'doctor provisioned or used another environment'
}
