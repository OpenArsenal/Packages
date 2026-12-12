#!/usr/bin/env bats
# Integration checks for destructive tasks and their fail-safe boundaries.

setup() {
  load 'test_helper/common'
  bats_repo_setup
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
