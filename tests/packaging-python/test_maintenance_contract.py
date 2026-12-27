# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Test toolkit maintenance with controlled upstream and native commands."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from maintenance_fixture import CODEC, prepare
from native_fixture import ROOT, calls, invoke, tree


def test_consumer_maintenance_lock_and_isolation(tmp_path):
    import time

    _, env = prepare(tmp_path, "recipe", "release", ROOT)
    pkgctl = tmp_path / "bin/pkgctl"
    pkgctl.unlink()
    pkgctl.write_text(
        '#!/usr/bin/bash\n[[ $# == 4 && $1 == version && $2 == check && $3 == --json && $4 == "$PACKAGES_DIR/demo" ]] || exit 83\ntouch "$FIXTURE/checked"\necho \'[]\'\n'
    )
    pkgctl.chmod(0o755)
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    env.update(
        PYTHONPATH=str(consumer),
        VIRTUAL_ENV=str(consumer / "foreign"),
        MISE_OFFLINE="true",
        MISE_TRUSTED_CONFIG_PATHS=str(consumer),
    )
    for scope in ("CONFIG", "DATA", "CACHE", "STATE"):
        env["MISE_" + scope + "_DIR"] = str(tmp_path / scope)
    for name in (
        "catalog",
        "update",
        "packaging_env",
        "import_recipe",
        "toolz",
        "pyalpm",
    ):
        (consumer / (name + ".py")).write_text(
            "raise RuntimeError('foreign module loaded')"
        )
    (consumer / "mise.toml").write_text(
        f'[task_config]\nincludes=["{ROOT}/.mise/tasks"]\n[vars]\npackaging_state_lock="isolated-maintenance"\n[tasks.hold]\nlock="{{{{ vars.packaging_state_lock }}}}"\nrun="touch ready && while [ ! -f release ]; do sleep 0.02; done"\n'
    )
    cli = ["mise", "run", "--skip-tools"]
    jobs = []
    try:
        holder = subprocess.Popen([*cli, "hold"], cwd=consumer, env=env)
        jobs.append(holder)
        deadline = time.monotonic() + 10
        while not (consumer / "ready").exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        for task in (["update", "--json", "demo"], ["aur:import", "fresh"]):
            jobs.append(
                subprocess.Popen(
                    [*cli, *task],
                    cwd=consumer,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            )
        time.sleep(0.3)
        assert all(job.poll() is None for job in jobs)
        assert not (tmp_path / "calls").exists()
    finally:
        (consumer / "release").touch()
        for job in jobs:
            try:
                job.wait(timeout=20)
            except subprocess.TimeoutExpired:
                job.kill()
                job.wait()
    assert jobs[1].returncode == 0
    assert jobs[1].stdout.read() == b"[]\n"
    assert (tmp_path / "checked").is_file()
    assert jobs[2].returncode == 0 and (tmp_path / "packages/fresh/PKGBUILD").is_file()


def run(root, workflow, case):
    argv, env = prepare(root, workflow, case, ROOT)
    packages = root / "packages"
    expected = tree(packages)
    if case == "defer":
        # pacman runs in a read-only mount namespace. Capture its call through a FIFO.
        fifo = root / "calls"
        os.mkfifo(fifo)
        fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        try:
            result = invoke(argv, root, env)
            log = [json.loads(line) for line in os.read(fd, 65536).splitlines()]
        finally:
            os.close(fd)
    else:
        result = invoke(argv, root, env)
        log = calls(root)
    assert not (root / "executed").exists()
    return result, log, expected


def check_download(call, root, version):
    url = f"https://chromium.googlesource.com/chromium/src.git/+/refs/tags/{version}/DEPS?format=TEXT"
    output = Path(call[-2])
    assert output.parent == root / "scratch" and output.name.startswith("tmp.")
    assert call == [
        "curl",
        str(root),
        "-sS",
        "-L",
        "-w",
        "%{http_code}",
        "-o",
        str(output),
        url,
    ]
    return url


REF = "ab" * 20
UPDATED = CODEC.replace("1.2.3.1", "1.2.3.2").replace("0" * 40, REF)


def update_message(recipe, fallback=False):
    note = "  DEPS resolved from Chromium public tag 1.2.3.1\n" if fallback else ""
    return (
        f"Updated {recipe}:\n  _chromium_version=1.2.3.2\n  _chromium_ffmpeg_ref={REF}\n"
        f"{note}\nRun updpkgsums next so the sigs.base64 checksum tracks the new ffmpeg ref.\n"
    )


@pytest.mark.parametrize("case", ["exact", "symlink", "fallback", "partial", "decode"])
def test_codec_pin(tmp_path, case):
    result, log, expected = run(tmp_path, "codec", case)
    packages = tmp_path / "packages"
    recipe = packages / "chromium-ffmpeg/PKGBUILD"
    first, *retries = log
    url = check_download(first, tmp_path, "1.2.3.2")
    fallback = case == "fallback"
    if fallback:
        (retry,) = retries
        check_download(retry, tmp_path, "1.2.3.1")
    else:
        assert not retries
    if case in ("partial", "decode"):
        assert result.returncode == 1 and not result.stdout
        assert (
            result.stderr
            == f"error: could not fetch Chromium DEPS for 1.2.3.2\nchecked: {url}\n"
        )
    else:
        assert result.returncode == 0
        assert result.stdout == update_message(recipe, fallback)
        assert result.stderr == (
            "warning: Chromium tag 1.2.3.2 was not public; using DEPS from nearest lower public tag 1.2.3.1\n"
            if fallback
            else ""
        )
        # A symlink must be replaced without overwriting its original target.
        expected[recipe] = (0o600, UPDATED.encode())
    assert tree(packages) == expected


def git_probe(root, directory):
    return [
        "git",
        str(root),
        "-C",
        str(directory),
        "rev-parse",
        "--is-inside-work-tree",
    ]


@pytest.mark.parametrize("case", ["latest", "noop"])
def test_codec_sync(tmp_path, case):
    result, log, expected = run(tmp_path, "codec", case)
    packages = tmp_path / "packages"
    directory = packages / "chromium-ffmpeg"
    probe, query, ffmpeg, chromium, download, sums, info = log
    stage = Path(query[1])
    assert stage.parent.parent == tmp_path / "scratch"
    assert stage.parent.name.startswith("codec-sync-") and stage.name == directory.name
    assert probe == git_probe(tmp_path, directory)
    assert query == [
        "nvchecker",
        str(stage),
        "--file",
        str(stage / ".nvchecker.toml"),
        "--logger",
        "json",
    ]
    assert ffmpeg == ["vercmp", str(tmp_path), "8.1.1", "8.1.1"]
    old = "1.2.3.2" if case == "noop" else "1.2.3.1"
    assert chromium == ["vercmp", str(tmp_path), "1.2.3.2", old]
    check_download(download, tmp_path, "1.2.3.2")
    assert sums == ["updpkgsums", str(stage)]
    assert info == ["makepkg", str(stage), "--printsrcinfo"]
    assert result.returncode == 0 and not result.stderr
    if case == "noop":
        message = "chromium-ffmpeg: already synchronized (8.1.1_1.2.3.2)\n"
    else:
        message = "chromium-ffmpeg: synchronized 8.1.1_1.2.3.1 -> 8.1.1_1.2.3.2; PKGBUILD and .SRCINFO updated\n"
        build = UPDATED.replace("pkgrel=3", "pkgrel=1").replace("'old'", "'fixture'")
        metadata = f"pkgbase = chromium-ffmpeg\n\tpkgver = 8.1.1_1.2.3.2\n\tpkgrel = 1\n\tsource = {REF}\npkgname = chromium-ffmpeg\n"
        expected[directory / "PKGBUILD"] = (0o751, build.encode())
        expected[directory / ".SRCINFO"] = (0o644, metadata.encode())
    assert result.stdout == update_message(stage / "PKGBUILD") + message
    assert tree(packages) == expected
    assert not stage.parent.exists()


@pytest.mark.parametrize("case", ["release", "list", "mixed"])
def test_check_versions(tmp_path, case):
    result, log, expected = run(tmp_path, "recipe", case)
    packages = tmp_path / "packages"
    command = ["pkgctl", str(tmp_path), "version", "check"]
    demo = str(packages / "demo")
    assert result.returncode == 0
    if case == "mixed":
        assert log == [
            [*command, "--verbose", "--json", demo, str(packages / "git-pkg")]
        ]
        commit = "b" * 40
        assert result.stdout == (
            f"Out-of-date\n  ! demo: upgrade from version 1.gabcdef0 to {commit}\n"
            f"  ! git-pkg: upstream Git commit changed (1.gabcdef0 -> {commit})\n"
        )
        assert not result.stderr
    else:
        assert log == [[*command, demo]]
        assert result.stderr == "  ! demo: upgrade from version 1 to 2\n"
        assert result.stdout == ("demo\n" if case == "list" else "")
    assert tree(packages) == expected


@pytest.mark.parametrize("case", ["apply", "defer"])
def test_release_publication(tmp_path, case):
    result, log, expected = run(tmp_path, "recipe", case)
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    packages = tmp_path / "packages"
    demo = packages / "demo"
    probe, upgrade, info, *checks = log
    stage = Path(upgrade[-1])
    assert stage.relative_to(tmp_path / "scratch").match("tmp.*/stage/demo")
    assert stage.parent.parent.parent == tmp_path / "scratch"
    assert probe == git_probe(tmp_path, demo)
    assert upgrade == ["pkgctl", str(tmp_path), "version", "upgrade", str(stage)]
    assert info == ["makepkg", str(stage), "--printsrcinfo"]
    if case == "defer":
        assert checks == [
            [
                "pacman",
                str(tmp_path),
                "--sync",
                "--print",
                "--print-format",
                "%n",
                "--noconfirm",
                "--nodeps",
                "--nodeps",
                "absent=3",
            ],
            ["makepkg", str(demo), "--printsrcinfo"],
        ]
        assert result.stderr == (
            "Deferred demo: exact dependency unavailable: absent=3\n"
            "  Existing PKGBUILD and .SRCINFO left unchanged; retry when the dependency is available.\n"
        )
    else:
        assert not checks and not result.stderr
        expected[demo / "PKGBUILD"] = (0o644, b"pkgver=2\n")
        expected[demo / ".SRCINFO"] = (
            0o644,
            b"pkgbase = demo\n\tpkgver = 2\n\tpkgrel = 1\npkgname = demo\n",
        )
    assert not stage.exists()
    assert tree(packages) == expected


@pytest.mark.parametrize("case", ["import", "auto", "forced"])
def test_import(tmp_path, case):
    result, log, _ = run(tmp_path, "aur", case)
    packages = tmp_path / "packages"
    demo = packages / "demo"
    assert result.returncode == 0 and not result.stderr
    assert result.stdout == f"Imported demo -> {demo}\n"
    urls = ["https://aur.archlinux.org/demo.git"]
    if case == "auto":
        urls.append(
            "https://gitlab.archlinux.org/archlinux/packaging/packages/demo.git"
        )
    for call, url in zip(log, urls, strict=True):
        stage = Path(call[-1])
        assert stage.parent == packages and stage.name.startswith(".import.")
        assert call == [
            "git",
            str(tmp_path),
            "clone",
            "--depth",
            "1",
            "--",
            url,
            str(stage),
        ]
    assert tree(packages) == {
        packages: (0o755, None),
        demo: (0o755 if case == "auto" else 0o700, None),
        demo / "PKGBUILD": (0o644, b'touch "$FIXTURE/executed"\n'),
    }
