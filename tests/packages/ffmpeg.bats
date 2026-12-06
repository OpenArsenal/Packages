#!/usr/bin/env bats
# File-backed integration coverage for both Chromium FFmpeg revision updaters.

setup() {
  load '../bats/test_helper/common'
  bats_repo_setup
}

@test "FFmpeg updaters fall back on HTTP 404 but stop on other HTTP errors" {
  (
  local tmp variant mode source_pkg ref
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin"
  ref=0123456789abcdef0123456789abcdef01234567
  printf "  'ffmpeg_revision': '%s',\n" "$ref" | base64 >"$tmp/deps.base64"

  cat >"$tmp/bin/curl" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
output="" url=""
while (( $# )); do
  case "$1" in
    -o) output="$2"; shift 2 ;;
    -w) shift 2 ;;
    -sS|-L) shift ;;
    *) url="$1"; shift ;;
  esac
done
[[ -n "$output" && -n "$url" ]] || exit 91
printf '%s\n' "$url" >>"$FFMPEG_CURL_LOG"
if [[ "${FFMPEG_TRANSPORT_FAIL:-0}" == 1 ]]; then
  exit 7
elif [[ "$url" == *'148.0.7778.221'* ]]; then
  code="${FFMPEG_HTTP_STATUS:-404}"
else
  code="${FFMPEG_FALLBACK_STATUS:-200}"
fi
if [[ "$code" == 200 ]]; then
  cat "$FFMPEG_DEPS_B64" >"$output"
else
  printf 'upstream error page\n' >"$output"
fi
printf '%s' "$code"
MOCK
  chmod +x "$tmp/bin/curl"

  for variant in chromium-ffmpeg vivaldi-ffmpeg; do
    source_pkg="$root/packages/$variant/update-ffmpeg-ref.sh"
    [[ -f "$source_pkg" ]] || fail "missing $variant updater"

    for mode in 500 403 429; do
      printf '_chromium_version=old\n_chromium_ffmpeg_ref=old\n_keep=original\n' >"$tmp/PKGBUILD"
      cp "$tmp/PKGBUILD" "$tmp/original"
      : >"$tmp/curl.log"
      if FFMPEG_HTTP_STATUS="$mode" FFMPEG_CURL_LOG="$tmp/curl.log" \
          FFMPEG_DEPS_B64="$tmp/deps.base64" PATH="$tmp/bin:$PATH" \
          bash "$source_pkg" 148.0.7778.221 "$tmp/PKGBUILD" >"$tmp/output" 2>&1; then
        fail "$variant incorrectly fell back after HTTP $mode"
      fi
      cmp -s "$tmp/original" "$tmp/PKGBUILD" ||
        fail "$variant changed PKGBUILD after HTTP $mode"
      [[ "$(wc -l <"$tmp/curl.log")" -eq 1 ]] ||
        fail "$variant probed an older tag after HTTP $mode"
      grep -Fq '148.0.7778.221' "$tmp/curl.log" ||
        fail "$variant did not request the intended Chromium tag"
    done

    printf '_chromium_version=old\n_chromium_ffmpeg_ref=old\n_keep=original\n' >"$tmp/PKGBUILD"
    : >"$tmp/curl.log"
    FFMPEG_HTTP_STATUS=404 FFMPEG_CURL_LOG="$tmp/curl.log" \
      FFMPEG_DEPS_B64="$tmp/deps.base64" PATH="$tmp/bin:$PATH" \
      bash "$source_pkg" 148.0.7778.221 "$tmp/PKGBUILD" >"$tmp/output" 2>&1 ||
      fail "$variant refused valid 404 fallback: $(cat "$tmp/output")"
    [[ "$(wc -l <"$tmp/curl.log")" -eq 2 ]] ||
      fail "$variant did not check exactly the requested and previous tags"
    grep -Fq '148.0.7778.220' "$tmp/curl.log" ||
      fail "$variant did not check the preceding public tag"
    grep -Fxq '_chromium_version=148.0.7778.221' "$tmp/PKGBUILD" ||
      fail "$variant lost the requested Chromium version on fallback"
    grep -Fxq "_chromium_ffmpeg_ref=$ref" "$tmp/PKGBUILD" ||
      fail "$variant did not use the older public tag's revision"
    grep -Fxq '_keep=original' "$tmp/PKGBUILD" ||
      fail "$variant changed unrelated PKGBUILD content"
    grep -Fq 'was not public' "$tmp/output" ||
      fail "$variant did not explain the genuine 404 fallback"

    # A caller outside the checkout still selects its own default PKGBUILD.
    (cd "$tmp" && printf '_chromium_version=old\n_chromium_ffmpeg_ref=old\n_vivaldi_major_version=8.0\n' >PKGBUILD
      printf 'unchanged\n' >.SRCINFO
      FFMPEG_HTTP_STATUS=200 FFMPEG_CURL_LOG="$tmp/curl.log" FFMPEG_DEPS_B64="$tmp/deps.base64" \
        PATH="$tmp/bin:$PATH" bash "$source_pkg" 148.0.7778.221 '' 8.3 >"$tmp/output" 2>"$tmp/errors"
      [[ ! -s "$tmp/errors" ]]
      grep -Fxq '_vivaldi_major_version=8.3' PKGBUILD
      grep -Fxq 'unchanged' .SRCINFO)

    run bash "$source_pkg" --help
    [[ "$status" == 0 && "$output" == *'usage: update-ffmpeg-ref.sh'* ]]
    run bash "$source_pkg" --latest unexpected
    [[ "$status" == 2 && "$output" == 'usage: updater --latest' ]]
    run bash "$source_pkg" invalid "$tmp/PKGBUILD"
    [[ "$status" == 2 && "$output" == *'invalid Chromium version'* ]]

    cp "$tmp/PKGBUILD" "$tmp/original"
    printf '@@@ invalid base64\n' >"$tmp/invalid"
    printf 'no matching DEPS field\n' | base64 >"$tmp/no-ref"
    for mode in transport decode no-ref missing; do
      local body="$tmp/deps.base64" exact=200 lower=200 transport=0 version=148.0.7778.221 expected_calls=1
      case "$mode" in
        transport) transport=1 ;;
        decode) body="$tmp/invalid" ;;
        no-ref) body="$tmp/no-ref" ;;
        missing) version=148.0.7778.1; lower=404; expected_calls=2 ;;
      esac
      : >"$tmp/curl.log"
      run env PATH="$tmp/bin:$PATH" FFMPEG_CURL_LOG="$tmp/curl.log" FFMPEG_DEPS_B64="$body" \
        FFMPEG_HTTP_STATUS="$exact" FFMPEG_FALLBACK_STATUS="$lower" FFMPEG_TRANSPORT_FAIL="$transport" \
        bash "$source_pkg" "$version" "$tmp/PKGBUILD"
      [[ "$status" == 1 ]] || fail "$variant accepted $mode: $output"
      [[ "$(wc -l <"$tmp/curl.log")" == "$expected_calls" ]] || fail "$variant probed unexpected tags: $mode"
      cmp -s "$tmp/original" "$tmp/PKGBUILD" || fail "$variant changed PKGBUILD after $mode"
    done
  done
  )
}
@test "FFmpeg updaters reject transport, invalid encoding and missing revisions without mutation" {
  (
  local tmp variant mode source_pkg
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  mkdir -p "$tmp/bin"
  cat >"$tmp/bin/curl" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
output=""
while (( $# )); do
  case "$1" in
    -o) output="$2"; shift 2 ;;
    -w) shift 2 ;;
    -sS|-L) shift ;;
    *) shift ;;
  esac
done
printf 'called\n' >>"$FFMPEG_CURL_LOG"
[[ "$FFMPEG_MODE" != transport ]] || exit 7
case "$FFMPEG_MODE" in
  invalid) printf 'not valid base64!' >"$output" ;;
  missing) printf "'other_revision': 'abc',\n" | base64 >"$output" ;;
  *) exit 91 ;;
esac
printf '200'
MOCK
  chmod +x "$tmp/bin/curl"

  for variant in chromium-ffmpeg vivaldi-ffmpeg; do
    source_pkg="$root/packages/$variant/update-ffmpeg-ref.sh"
    for mode in transport invalid missing; do
      printf '_chromium_version=old\n_chromium_ffmpeg_ref=old\n_keep=original\n' >"$tmp/PKGBUILD"
      cp "$tmp/PKGBUILD" "$tmp/original"
      : >"$tmp/curl.log"
      if FFMPEG_MODE="$mode" FFMPEG_CURL_LOG="$tmp/curl.log" PATH="$tmp/bin:$PATH" \
          bash "$source_pkg" 148.0.7778.221 "$tmp/PKGBUILD" >"$tmp/output" 2>&1; then
        fail "$variant accepted $mode DEPS metadata"
      fi
      cmp -s "$tmp/original" "$tmp/PKGBUILD" ||
        fail "$variant changed PKGBUILD on $mode DEPS metadata"
      [[ "$(wc -l <"$tmp/curl.log")" -eq 1 ]] ||
        fail "$variant retried another tag after $mode failure"
    done
  done
  )
}
