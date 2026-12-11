#!/usr/bin/env bats
# repo maintenance integration tests — existing behavior retained.
# Each test is independently isolated by bats-core; fixture subshells preserve
# the original EXIT-trap cleanup semantics.

setup() {
  load 'test_helper/common'
  bats_repo_setup
  # These cases inject Bash functions and emulate the original bsdtar CLI.
  # The Python workers replay the public contracts in the native suite.
  oracle="$root/tests/fixtures/phase7-repo"
  fixture="$BATS_TEST_TMPDIR/consumer"
  mkdir "$fixture"
  printf '[task_config]\nincludes=["%s/.mise/tasks"]\n[vars]\npackaging_state_lock="openarsenal-packaging-state"\n' "$oracle" >"$fixture/mise.toml"
  export MISE_TRUSTED_CONFIG_PATHS="$fixture:$oracle"
}

@test "Mise repo update preview cannot provision an absent repository" {
  (
  local tmp command
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir "$tmp/bin"
  export REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/demo.db" PATH="$tmp/bin:$PATH" TEST_TMP="$tmp"
  for command in sudo install repo-add pacman; do
    cat >"$tmp/bin/$command" <<'MOCK'
#!/usr/bin/env bash
touch "$TEST_TMP/mutation-attempted"
exit 78
MOCK
    chmod +x "$tmp/bin/$command"
  done
  if (cd "$fixture" && mise run repo:update --dry-run --refresh-sync) >"$tmp/log" 2>&1; then
    fail 'preview unexpectedly found a repository to inspect'
  fi
  grep -Fq "unable to enumerate package archives in $REPO_DIR" "$tmp/log" || fail "unexpected preview error: $(cat "$tmp/log")"
  [[ ! -e "$REPO_DIR" && ! -e "$tmp/mutation-attempted" ]] || fail 'preview attempted to create or mutate repository state'
  )
}

@test "Mise serializes repository validation and publication across separate invocations" {
  (
  local tmp writer='' pruner='' i
  tmp="$(mktemp -d)"
  trap 'touch "$tmp/release"; if [[ -n "$writer" ]]; then wait "$writer" || true; fi; if [[ -n "$pruner" ]]; then wait "$pruner" || true; fi; rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/repo"
  export REPO_DIR="$tmp/repo" REPO_DB="$tmp/repo/demo.db" PATH="$tmp/bin:$PATH" TEST_TMP="$tmp"
  touch "$REPO_DB" "$REPO_DIR/demo-1-1-any.pkg.tar.zst"

  cat >"$tmp/bin/repo-add" <<'MOCK'
#!/usr/bin/env bash
[[ "$1" != --help ]] || exit 0
[[ "$1" == "$TEST_TMP/repo/demo.db" ]] || exit 89
touch "$TEST_TMP/held"
for ((i=0; i<600; i++)); do
  [[ ! -e "$TEST_TMP/release" ]] || exit 0
  sleep .05
done
exit 90
MOCK
  cat >"$tmp/bin/bsdtar" <<'MOCK'
#!/usr/bin/env bash
touch "$TEST_TMP/prune-inspected"
case "$1" in
  -tf) printf 'demo/desc\n' ;;
  -xOf) printf '%%NAME%%\ndemo\n%%VERSION%%\n1-1\n%%FILENAME%%\ndemo-1-1-any.pkg.tar.zst\n' ;;
  *) exit 91 ;;
esac
MOCK
  printf '#!/usr/bin/env bash\nprintf "demo 1-1\\n"\n' >"$tmp/bin/pacman"
  printf '#!/usr/bin/env bash\nexit 0\n' >"$tmp/bin/paccache"
  chmod +x "$tmp/bin/"*

  cd "$fixture"
  mise run repo:update >"$tmp/writer.log" 2>&1 & writer=$!
  for ((i=0; i<400; i++)); do
    [[ ! -e "$tmp/held" ]] || break
    kill -0 "$writer" 2>/dev/null || fail "writer stopped: $(cat "$tmp/writer.log")"
    sleep .05
  done
  [[ -e "$tmp/held" ]] || fail 'writer never reached mocked publication'

  mise run repo:prune --dry-run >"$tmp/pruner.log" 2>&1 & pruner=$!
  for ((i=0; i<400; i++)); do
    grep -q 'waiting for lock openarsenal-packaging-state' "$tmp/pruner.log" && break
    [[ ! -e "$tmp/prune-inspected" ]] || fail 'prune read the database during publication'
    kill -0 "$pruner" 2>/dev/null || fail "pruner stopped: $(cat "$tmp/pruner.log")"
    sleep .05
  done
  grep -q 'waiting for lock openarsenal-packaging-state' "$tmp/pruner.log" || fail 'prune never waited for the shared lock'
  [[ ! -e "$tmp/prune-inspected" ]] || fail 'prune read the database while waiting'
  touch "$tmp/release"
  wait "$writer" || fail "mocked publication failed: $(cat "$tmp/writer.log")"
  writer=''
  wait "$pruner" || fail "prune preview failed: $(cat "$tmp/pruner.log")"
  pruner=''
  [[ -e "$tmp/prune-inspected" ]] || fail 'prune did not resume after publication'
  )
}

@test "Prune retention options parse as named mise flags and reach paccache" {
  command -v mise >/dev/null 2>&1 || skip 'mise required for parser-level regression'
  (
  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin" "$tmp/served repo"
  export PKGBUILDS_ROOT="$root" REPO_DIR="$tmp/served repo"
  export REPO_DB="$REPO_DIR/test.db" TEST_TMP="$tmp" PATH="$tmp/bin:$PATH"
  touch "$REPO_DB"

  cat >"$tmp/bin/bsdtar" <<'MOCK'
#!/usr/bin/env bash
case "$1" in
  -tf) printf 'demo/desc\n' ;;
  -xOf) printf '%%NAME%%\ndemo\n%%VERSION%%\n1-1\n%%FILENAME%%\ndemo-1-1-any.pkg.tar.zst\n' ;;
  *) exit 22 ;;
esac
MOCK
  cat >"$tmp/bin/paccache" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$@" >"$TEST_TMP/paccache-args"
MOCK
  chmod +x "$tmp/bin/"*

  (cd "$fixture" && mise run repo:prune --keep 5 --min-atime 7d --dry-run) >"$tmp/log" 2>&1 ||
    fail "mise rejected named prune retention flags: $(cat "$tmp/log")"
  [[ -f "$tmp/paccache-args" ]] || fail 'prune parser never invoked paccache'
  grep -Fxq -- '-k' "$tmp/paccache-args" || fail 'paccache missing -k flag'
  grep -Fxq -- '5' "$tmp/paccache-args" || fail 'paccache missing requested retention count'
  grep -Fxq -- '--min-atime' "$tmp/paccache-args" || fail 'paccache missing --min-atime'
  grep -Fxq -- '7d' "$tmp/paccache-args" || fail 'paccache missing requested minimum access age'

  rm -f "$tmp/paccache-args"
  (cd "$fixture" && mise run repo:prune --dry-run) >"$tmp/log" 2>&1 ||
    fail "default prune CLI invocation failed: $(cat "$tmp/log")"
  grep -Fxq -- '2' "$tmp/paccache-args" ||
    fail 'default retention count no longer reaches paccache'
  if grep -Fxq -- '--min-atime' "$tmp/paccache-args"; then
    fail 'unset optional min-atime was unexpectedly passed to paccache'
  fi
  )
}
