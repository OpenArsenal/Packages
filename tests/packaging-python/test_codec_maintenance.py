# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Codec candidate fault injection at real publication boundaries."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CODEC = ROOT / ".mise/lib/pkg/codec.py"


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("after", ["PKGBUILD", ".SRCINFO"])
def test_signal_after_kernel_rename(tmp_path, number, after):
    script = """
import os,runpy,signal,sys
from pathlib import Path
module=runpy.run_path(sys.argv[1])
signal.signal(signal.SIGTERM,module['terminate'])
root=Path.cwd()
replace=os.replace
def interrupt(src,dst):
    replace(src,dst)
    if dst.name==sys.argv[2]:
        os.kill(os.getpid(),int(sys.argv[3]))
os.replace=interrupt
try:
    module['install_pair'](root,root/'candidate','new info',[b'old build',b'old info'])
except module['Terminated']:
    sys.exit(143)
"""
    for name, data in (
        ("PKGBUILD", b"old build"),
        (".SRCINFO", b"old info"),
        ("candidate", b"new build"),
    ):
        (tmp_path / name).write_bytes(data)
    proc = subprocess.run(
        [sys.executable, "-IB", "-c", script, str(CODEC), after, str(int(number))],
        cwd=tmp_path,
        check=False,
        capture_output=True,
    )
    assert proc.returncode == (143 if number == signal.SIGTERM else -signal.SIGINT)
    for pattern, original in (
        (".PKGBUILD.codec-*", b"old build"),
        ("..SRCINFO.codec-*", b"old info"),
    ):
        (backup,) = tmp_path.glob(pattern)
        assert os.fsencode(backup) in proc.stderr
        assert backup.read_bytes() == original
    assert (tmp_path / "PKGBUILD").read_bytes() == b"new build"
    assert (tmp_path / ".SRCINFO").read_bytes() == (
        b"new info" if after == ".SRCINFO" else b"old info"
    )


@pytest.mark.parametrize("patch, first", [("008", 8), ("010", 10)])
def test_codec_patch_is_decimal(patch, first, monkeypatch):
    import runpy

    resolve = runpy.run_path(str(CODEC))["resolve"]
    calls = []
    ref = "ab" * 20

    def download(version):
        calls.append(version)
        return None if len(calls) == 1 else f"'ffmpeg_revision': '{ref}'".encode()

    monkeypatch.setitem(resolve.__globals__, "download_deps", download)
    assert resolve(f"1.2.3.{patch}") == (ref, f"1.2.3.{first - 1}")
    assert calls == [f"1.2.3.{first}", f"1.2.3.{first - 1}"]


def test_curl_status_44_is_transport_failure(tmp_path):
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\necho invoked >> "$CALLS"\nexit 44\n')
    curl.chmod(0o755)
    recipe = tmp_path / "PKGBUILD"
    recipe.touch()
    proc = subprocess.run(
        [sys.executable, "-IB", CODEC, tmp_path, "1.2.3.2", recipe],
        env={
            **os.environ,
            "CALLS": str(tmp_path / "calls"),
            "PATH": f"{tmp_path}:/usr/bin",
        },
        check=False,
        capture_output=True,
    )
    assert proc.returncode == 1
    assert (tmp_path / "calls").read_text() == "invoked\n"
    assert b"could not fetch Chromium DEPS for 1.2.3.2\n" in proc.stderr
    assert recipe.read_bytes() == b""


def test_copy_worktree_inputs(tmp_path):
    import runpy

    stage = runpy.run_path(str(CODEC.parent / "staging.py"))["stage_recipe"]
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    subprocess.run(["git", "init", "-q", recipe], check=True)
    (recipe / ".gitignore").write_text("ignored*\n")
    (recipe / "PKGBUILD").write_bytes(b"version=1\n")
    (recipe / "gone").touch()
    subprocess.run(["git", "-C", recipe, "add", "."], check=True)
    (recipe / "gone").unlink()
    (recipe / "PKGBUILD").write_bytes(b"working version\n")
    (recipe / "PKGBUILD").chmod(0o751)
    (recipe / "ignored-build-output").touch()
    (recipe / "patch with spaces").write_bytes(b"local")
    (recipe / "patchlink").symlink_to("patch with spaces")
    dst = tmp_path / "stage"
    stage(recipe, dst)
    assert (dst / "PKGBUILD").read_bytes() == b"working version\n"
    assert (dst / "PKGBUILD").stat().st_mode & 0o777 == 0o751
    assert (dst / "patchlink").is_symlink()
    assert (dst / "patchlink").read_bytes() == b"local"
    assert not (dst / "gone").exists()
    assert not (dst / "ignored-build-output").exists()
    (recipe / ".SRCINFO").symlink_to("missing")
    with pytest.raises(ValueError, match="symlinked recipe metadata"):
        stage(recipe, tmp_path / "invalid")


def test_term_after_first_backup_is_cleaned_up(tmp_path, monkeypatch, capsys):
    import runpy

    codec = runpy.run_path(str(CODEC))
    build, info, candidate = (
        tmp_path / n for n in ("PKGBUILD", ".SRCINFO", "candidate")
    )
    build.write_bytes(b"old")
    info.write_bytes(b"old metadata")
    candidate.write_bytes(b"new")
    unlink = Path.unlink

    def interrupt_after_removal(path, **kwargs):
        existed = path.exists()
        unlink(path, **kwargs)
        if existed and path.name.startswith(".PKGBUILD.codec-"):
            raise codec["Terminated"]

    monkeypatch.setattr(Path, "unlink", interrupt_after_removal)
    with pytest.raises(codec["Terminated"]):
        codec["install_pair"](
            tmp_path, candidate, "new metadata", [b"old", b"old metadata"]
        )
    (remaining,) = tmp_path.glob("..SRCINFO.codec-*")
    assert remaining.read_bytes() == b"old metadata"
    assert str(remaining) in capsys.readouterr().err
    assert build.read_bytes() == b"new" and info.read_bytes() == b"new metadata"
