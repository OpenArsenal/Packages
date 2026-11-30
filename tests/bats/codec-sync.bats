#!/usr/bin/env bats
# Exercise the public --latest entrypoints without network or Arch build tools.
setup() {
  load 'test_helper/common'
  bats_repo_setup
}

codec_fixture() {
  local name="$1" target="$2" script="$3"
  fixture="$BATS_TEST_TMPDIR/fixture"
  dir="$fixture/packages/$name"
  mkdir -p "$dir" "$fixture/.mise/lib/pkg" "$fixture/.mise/scripts" "$fixture/bin"
  cp "$root/.mise/lib/pkg/update.sh" "$fixture/.mise/lib/pkg/"
  cp "$root/.mise/scripts/codec-sync.py" "$fixture/.mise/scripts/"
  cp "$root/.mise/scripts/codec-ref.sh" "$fixture/.mise/scripts/"
  cp "$root/packages/$name/$script" "$dir/"
  cp "$root/packages/$name/.nvchecker.toml" "$dir/"
  export PATH="$fixture/bin:$PATH" TARGET_VERSION="$target"
  export VIVALDI_VERSION=8.3 CODEC_SERIES=8.3
  export CODEC_MODE=success
  export CODEC_REF=0123456789abcdef0123456789abcdef01234567
  export CODEC_NAME="$name"
  export CODEC_LOG="$fixture/calls"

  cat >"$fixture/bin/nvchecker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == --file && -f "$2" ]] || exit 90
printf 'nvchecker\n' >>"$CODEC_LOG"
[[ "$CODEC_MODE" != query-fail ]] || exit 42
printf '{"event":"updated","name":"%s","version":"%s"}\n' "$CODEC_NAME" "$TARGET_VERSION"
if [[ "$CODEC_NAME" == vivaldi-ffmpeg ]]; then
  printf '{"event":"updated","name":"%s:vivaldi","version":"%s"}\n' "$CODEC_NAME" "$VIVALDI_VERSION"
  printf '{"event":"updated","name":"%s:codec-series","version":"%s"}\n' "$CODEC_NAME" "$CODEC_SERIES"
fi
MOCK

  cat >"$fixture/bin/vercmp" <<'MOCK'
#!/usr/bin/env python3
import sys
a, b = (tuple(map(int, v.split("."))) for v in sys.argv[1:])
print((a > b) - (a < b))
MOCK

  cat >"$fixture/bin/curl" <<'MOCK'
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
[[ -n "$output" && "$url" == *'/DEPS?format=TEXT' ]] || exit 91
printf '%s\n' "$url" >>"$CODEC_LOG"
if [[ "$CODEC_MODE" == ref-fail ]]; then
  printf '503'
else
  printf "  'ffmpeg_revision': '%s',\n" "$CODEC_REF" | base64 >"$output"
  printf '200'
fi
MOCK

  cat >"$fixture/bin/updpkgsums" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ -n "${SRCDEST:-}" && -d "$SRCDEST" && -f PKGBUILD ]] || exit 92
printf 'checksums\n' >>"$CODEC_LOG"
sed -i "s/^sha256sums=.*/sha256sums=('refreshed')/" PKGBUILD
[[ "$CODEC_MODE" != checksum-fail ]] || exit 43
MOCK

  cat >"$fixture/bin/makepkg" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == --printsrcinfo ]] || exit 93
source ./PKGBUILD
[[ "$CODEC_MODE" != metadata-fail ]] || exit 44
if [[ "$CODEC_MODE" == wrong-metadata ]]; then pkgver=0; fi
printf 'pkgbase = %s\n\tpkgver = %s\n\tpkgrel = %s\n\tsource = %s\n\tsha256sums = %s\n\npkgname = %s\n' \
  "$pkgname" "$pkgver" "$pkgrel" "${source[0]}" "${sha256sums[0]}" "$pkgname"
MOCK
  chmod +x "$fixture/bin/"*

  cat >"$dir/PKGBUILD" <<'RECIPE'
pkgname=vivaldi-ffmpeg
_ffmpeg_pkgver=8.1.1
_chromium_version=156.0.8078.91
_vivaldi_major_version=8.0
pkgver=${_ffmpeg_pkgver}_${_chromium_version}
pkgrel=3
# Chromium 156.0.8078.91 third_party/ffmpeg submodule commit.
_chromium_ffmpeg_ref=0000000000000000000000000000000000000000
source=("sigs.base64::https://example.invalid/${_chromium_ffmpeg_ref}")
sha256sums=('old')
RECIPE
  sed -i "s/^pkgname=.*/pkgname=$name/" "$dir/PKGBUILD"
  if [[ "$name" == vivaldi-ffmpeg ]]; then
    sed -i '/^pkgver=/s/$/_${_vivaldi_major_version}/' "$dir/PKGBUILD"
  fi
  (cd "$dir" && makepkg --printsrcinfo) >"$dir/.SRCINFO"
  cp "$dir/PKGBUILD" "$fixture/original-build"
  cp "$dir/.SRCINFO" "$fixture/original-info"
}

@test "Vivaldi codec latest synchronizes FFmpeg Chromium and browser installation version" {
  codec_fixture vivaldi-ffmpeg 8.1.2_156.0.8078.99_8.3 update-ffmpeg-ref.sh
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -eq 0 ]] || fail "$output"
  grep -Fxq '_ffmpeg_pkgver=8.1.2' "$dir/PKGBUILD" || fail 'FFmpeg version not updated'
  grep -Fxq '_chromium_version=156.0.8078.99' "$dir/PKGBUILD" || fail 'Chromium version not updated'
  grep -Fxq '_vivaldi_major_version=8.3' "$dir/PKGBUILD" || fail 'Vivaldi install suffix not updated'
  grep -Fxq "_chromium_ffmpeg_ref=$CODEC_REF" "$dir/PKGBUILD" || fail 'Vivaldi ref not updated'
  grep -Fq 'pkgver = 8.1.2_156.0.8078.99_8.3' "$dir/.SRCINFO" || fail 'combined version not updated'
}

@test "Codec synchronization preserves recipe files after upstream or generation failures" {
  codec_fixture vivaldi-ffmpeg 8.1.2_156.0.8078.99_8.3 update-ffmpeg-ref.sh
  local mode
  for mode in query-fail ref-fail checksum-fail metadata-fail wrong-metadata; do
    export CODEC_MODE="$mode"
    run bash "$dir/update-ffmpeg-ref.sh" --latest
    [[ "$status" -ne 0 ]] || fail "accepted $mode"
    cmp -s "$fixture/original-build" "$dir/PKGBUILD" || fail "PKGBUILD changed after $mode"
    cmp -s "$fixture/original-info" "$dir/.SRCINFO" || fail "SRCINFO changed after $mode"
  done
  export CODEC_MODE=success TARGET_VERSION=8.1.2_155.0.8000.1_8.3
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -ne 0 && "$output" == *'refusing to downgrade'* ]] || fail "accepted Chromium downgrade: $output"
  cmp -s "$fixture/original-build" "$dir/PKGBUILD" || fail 'downgrade modified recipe'
  cmp -s "$fixture/original-info" "$dir/.SRCINFO" || fail 'downgrade modified metadata'
  export TARGET_VERSION=9.0_156.0.8078.99_8.3
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -ne 0 && "$output" == *'FFmpeg major changed'* ]] || fail "accepted ABI change: $output"
  cmp -s "$fixture/original-build" "$dir/PKGBUILD" || fail 'ABI change modified recipe'
  cmp -s "$fixture/original-info" "$dir/.SRCINFO" || fail 'ABI change modified metadata'
  export TARGET_VERSION=8.2.0_156.0.8078.99_8.3
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -ne 0 && "$output" == *'FFmpeg maintenance series changed'* ]] || fail "accepted unreviewed patch series: $output"
  cmp -s "$fixture/original-build" "$dir/PKGBUILD" || fail 'series change modified recipe'
  cmp -s "$fixture/original-info" "$dir/.SRCINFO" || fail 'series change modified metadata'
}

@test "Codec pair replacement restores originals or retains backups if restoring fails" {
  python3 -B - "$root/.mise/scripts/codec-sync.py" "$BATS_TEST_TMPDIR" <<'PY'
import importlib.util
import os
from pathlib import Path
import sys
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("codec_sync", sys.argv[1])
codec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(codec)
work = Path(sys.argv[2])
replace = os.replace
candidate = work / "candidate"
candidate.write_bytes(b"new build")
for restore_fails in (False, True):
    directory = work / str(restore_fails)
    directory.mkdir()
    build = directory / "PKGBUILD"
    info = directory / ".SRCINFO"
    original = [b"old build", b"old info"]
    build.write_bytes(original[0])
    info.write_bytes(original[1])
    calls = []

    def fail_replace(src, dst):
        calls.append(dst)
        if len(calls) == 2 or (len(calls) == 3 and restore_fails):
            raise OSError("injected rename failure")
        replace(src, dst)

    try:
        with patch.object(codec.os, "replace", side_effect=fail_replace):
            codec.install_pair(directory, candidate, "new info", original)
    except (OSError, ValueError) as error:
        assert info.read_bytes() == original[1]
        assert len(calls) == 3
        backups = list(directory.glob(".PKGBUILD.codec-*"))
        if restore_fails:
            assert len(backups) == 1 and backups[0].read_bytes() == original[0]
            assert str(backups[0]) in str(error)
        else:
            assert not backups and build.read_bytes() == original[0]
    else:
        raise AssertionError("pair replacement accepted a failed second rename")

# A signal can arrive after the kernel has already completed the second rename.
directory = work / "interrupted"
directory.mkdir()
build = directory / "PKGBUILD"
info = directory / ".SRCINFO"
build.write_bytes(original[0])
info.write_bytes(original[1])

def interrupt_replace(src, dst):
    replace(src, dst)
    if dst == info:
        raise KeyboardInterrupt

try:
    with patch.object(codec.os, "replace", side_effect=interrupt_replace):
        codec.install_pair(directory, candidate, "new info", original)
except KeyboardInterrupt:
    assert build.read_bytes() == b"new build" and info.read_bytes() == b"new info"
    assert next(directory.glob(".PKGBUILD.codec-*")).read_bytes() == original[0]
    assert next(directory.glob("..SRCINFO.codec-*")).read_bytes() == original[1]
else:
    raise AssertionError("pair replacement swallowed the interrupt")
PY
}

@test "Codec synchronization increments pkgrel when repairing an unchanged version" {
  codec_fixture chromium-ffmpeg 8.1.1_156.0.8078.91 update-ffmpeg-ref.sh
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -eq 0 ]] || fail "$output"
  grep -Fxq 'pkgrel=4' "$dir/PKGBUILD" || fail 'pkgrel not incremented after pin repair'
  grep -Fq 'pkgrel = 4' "$dir/.SRCINFO" || fail 'pkgrel metadata not updated'
  cp "$dir/PKGBUILD" "$fixture/repaired-build"
  cp "$dir/.SRCINFO" "$fixture/repaired-info"
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -eq 0 ]] || fail "$output"
  cmp -s "$fixture/repaired-build" "$dir/PKGBUILD" || fail 'unchanged recipe was modified'
  cmp -s "$fixture/repaired-info" "$dir/.SRCINFO" || fail 'unchanged metadata was modified'
}

@test "Vivaldi codec series changes are detected and mismatched Arch releases are refused" {
  codec_fixture vivaldi-ffmpeg 8.1.1_156.0.8078.91_8.3 update-ffmpeg-ref.sh
  export CODEC_SERIES=8.2
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -ne 0 && "$output" == *'are not synchronized'* ]] || fail "accepted mismatched codec series: $output"
  cmp -s "$fixture/original-build" "$dir/PKGBUILD" || fail 'mismatched codec changed recipe'
  cmp -s "$fixture/original-info" "$dir/.SRCINFO" || fail 'mismatched codec changed metadata'
  export CODEC_SERIES=8.3
  run bash "$dir/update-ffmpeg-ref.sh" --latest
  [[ "$status" -eq 0 ]] || fail "$output"
  grep -Fxq '_vivaldi_major_version=8.3' "$dir/PKGBUILD" || fail 'series not updated'
  grep -Fxq 'pkgrel=1' "$dir/PKGBUILD" || fail 'release not reset for series change'
  grep -Fq 'pkgver = 8.1.1_156.0.8078.91_8.3' "$dir/.SRCINFO" || fail 'series absent from package version'
}
