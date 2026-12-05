#!/usr/bin/env bats

setup() {
  load 'test_helper/common'
  bats_repo_setup
  local reference
  reference="$(bats_build_reference)"
  source "$reference/.mise/lib/pkg.sh"
  calls="$BATS_TEST_TMPDIR/calls"
  package="$BATS_TEST_TMPDIR/"$'recipe with spaces\tand newline\nnon-utf8-\xff'
  mkdir -p -- "$package"
  touch -- "$package/PKGBUILD"
  mise() { printf '%s\n' "$*" >>"$calls"; }
  pkg::build_plan() { printf '%s\0' "${PKG_PLAN[@]}" >"$BATS_TEST_TMPDIR/executed"; }
}

@test "The checked plan preserves raw paths and validates an empty plan" {
  pkg::planner() { printf '%s\0\0' "$package"; }
  pkg::plan_and_build false demo
  [[ "$(cat "$calls")" == $'run repo:create\nrun chroot:create' ]]
  printf '%s\0' "$package" >"$BATS_TEST_TMPDIR/expected"
  cmp "$BATS_TEST_TMPDIR/expected" "$BATS_TEST_TMPDIR/executed"

  rm -- "$calls" "$BATS_TEST_TMPDIR/executed"
  pkg::planner() { printf '\0'; }
  run pkg::plan_and_build false demo
  [[ "$status" == 0 && "$output" == 'No packages need building.' ]]
  [[ ! -e "$calls" && ! -e "$BATS_TEST_TMPDIR/executed" ]]
}

@test "Bad frames and failed producers can never reach provisioning" {
  pkg::planner() {
    case "$mode" in
      no-data) : ;;
      missing-marker) printf '%s\0' "$package" ;;
      partial-record) printf '%s' "$package" ;;
      extra-record) printf '%s\0\0%s\0' "$package" "$package" ;;
      extra-marker) printf '\0\0' ;;
      trailing-partial) printf '%s\0\0junk' "$package" ;;
      not-a-package) printf '%s\0%s\0\0' "$package" "$BATS_TEST_TMPDIR" ;;
      duplicate) printf '%s\0%s\0\0' "$package" "$package" ;;
      failed) printf '%s\0\0' "$package"; return 47 ;;
    esac
  }

  for mode in no-data missing-marker partial-record extra-record extra-marker trailing-partial not-a-package duplicate failed; do
    output_plan=(old)
    if pkg::read_plan output_plan pkg::planner paths >/dev/null 2>&1; then
      fail "accepted bad frame: $mode"
    fi
    [[ "${#output_plan[@]}" == 0 ]] || fail "retained a partial plan for $mode"
    run pkg::plan_and_build false demo
    [[ "$status" != 0 && ! -e "$calls" && ! -e "$BATS_TEST_TMPDIR/executed" ]]
    if [[ "$mode" == failed ]]; then
      [[ "$status" == 47 ]]
    fi
  done
}
