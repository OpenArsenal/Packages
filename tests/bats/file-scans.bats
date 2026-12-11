#!/usr/bin/env bats
# File-backed integration tests: discovery must finish before mutation.

setup() {
  load 'test_helper/common'
  bats_repo_setup
}

@test "Repository pruning refuses a partial archive scan" {
  (
  local tmp orphan
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/repo"
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/test.db"
  export PATH="$tmp/bin:$PATH"
  orphan="$REPO_DIR/orphan-1-1-x86_64.pkg.tar.zst"
  touch "$REPO_DB" "$orphan" "$orphan.sig"

  cat >"$tmp/bin/bsdtar" <<'MOCK'
#!/usr/bin/env bash
case "$1" in
  -tf) printf 'kept/desc\n' ;;
  -xOf) printf '%%NAME%%\nkept\n%%VERSION%%\n1-1\n%%FILENAME%%\nkept-1-1-x86_64.pkg.tar.zst\n' ;;
  *) exit 2 ;;
esac
MOCK
  cat >"$tmp/bin/paccache" <<'MOCK'
#!/usr/bin/env bash
exit 0
MOCK
  cat >"$tmp/bin/pacman" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" == -Qp && "$2" == -- ]] || exit 2
printf 'orphan 1-1\n'
MOCK
  cat >"$tmp/bin/find" <<'MOCK'
#!/usr/bin/env bash
if [[ "${SCAN_MODE:-ok}" == partial ]]; then
  printf '%s\0' "$REPO_DIR/orphan-1-1-x86_64.pkg.tar.zst"
  exit 47
fi
exec /usr/bin/find "$@"
MOCK
  chmod +x "$tmp/bin/"*

  if SCAN_MODE=partial bash "$root/tests/fixtures/phase7-repo/.mise/tasks/repo/prune" >"$tmp/log" 2>&1; then
    fail 'repository pruning accepted a partial archive scan'
  fi
  [[ -f "$orphan" && -f "$orphan.sig" ]] ||
    fail 'failed archive scan removed a package or its signature'
  grep -Fq 'unable to enumerate repository archives' "$tmp/log" ||
    fail 'failed archive scan did not explain the error'

  SCAN_MODE=ok bash "$root/tests/fixtures/phase7-repo/.mise/tasks/repo/prune" >"$tmp/log" 2>&1 ||
    fail "valid repository prune failed: $(cat "$tmp/log")"
  [[ ! -e "$orphan" && ! -e "$orphan.sig" ]] ||
    fail 'valid repository prune left unindexed archive or signature'

  touch "$orphan" "$orphan.sig"
  ln -s "$REPO_DIR" "$tmp/repo-link"
  REPO_DIR="$tmp/repo-link" SCAN_MODE=ok bash "$root/tests/fixtures/phase7-repo/.mise/tasks/repo/prune" >"$tmp/log" 2>&1 ||
    fail "prune through the configured repository symlink failed: $(cat "$tmp/log")"
  [[ ! -e "$orphan" && ! -e "$orphan.sig" ]] ||
    fail 'prune skipped archive inspection through a configured repository symlink'
  )
}
