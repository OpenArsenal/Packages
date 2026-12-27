# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic upstream data for recipe maintenance and import tasks."""

import os

from native_fixture import link_commands

CODEC = """_ffmpeg_pkgver=8.1.1
_chromium_version=1.2.3.1
_chromium_ffmpeg_ref=0000000000000000000000000000000000000000
pkgrel=3
sha256sums=('old')
"""


def prepare(root, workflow, case, toolkit):
    commands = root / "bin"
    commands.mkdir()
    link_commands(
        commands,
        "maintenance",
        (
            "git",
            "pacman",
            "pkgctl",
            "makepkg",
            "nvchecker",
            "curl",
            "updpkgsums",
            "vercmp",
        ),
    )
    packages = root / "packages"
    packages.mkdir()
    scratch = root / "scratch"
    scratch.mkdir()
    env = {
        **os.environ,
        "PATH": f"{commands}:/usr/bin",
        "LC_ALL": "C",
        "FIXTURE": str(root),
        "TMPDIR": str(scratch),
        "CASE": case,
        "PACKAGES_DIR": str(packages),
        "PACKAGES_FILE": str(root / "requests"),
        "REPO_DIR": "",
        "XDG_CONFIG_HOME": str(root / "xdg"),
    }
    env = {key: value for key, value in env.items() if not key.startswith("usage_")}
    if workflow == "codec":
        directory = packages / "chromium-ffmpeg"
        directory.mkdir()
        recipe = directory / "PKGBUILD"
        recipe.write_text(CODEC)
        recipe.chmod(0o751)
        (directory / ".nvchecker.toml").touch()
        (directory / ".SRCINFO").write_bytes(b"old info\n")
        if case == "symlink":
            recipe.rename(directory / "original")
            recipe.symlink_to("original")
        if case == "noop":
            recipe.write_text(
                CODEC.replace("1.2.3.1", "1.2.3.2")
                .replace("0" * 40, "ab" * 20)
                .replace("pkgrel=3", "pkgrel=1")
                .replace("('old')", "('fixture')")
            )
            (directory / ".SRCINFO").write_text(
                "pkgbase = chromium-ffmpeg\n\tpkgver = 8.1.1_1.2.3.2\n\tpkgrel = 1\n\tsource = "
                + "ab" * 20
                + "\npkgname = chromium-ffmpeg\n"
            )
        args = ["--latest"] if case in {"latest", "noop"} else ["1.2.3.2", str(recipe)]
        return [
            "/usr/bin/python3",
            "-IB",
            toolkit / ".mise/lib/pkg/codec.py",
            directory,
            *args,
        ], env
    if workflow == "aur":
        if case == "forced":
            (packages / "demo").mkdir()
            (packages / "demo/original").touch()
        env.update(usage_packages="demo", usage_force=str(case == "forced").lower())
        return [toolkit / ".mise/tasks/aur/import"], env
    if case == "defer":
        # Real pacman resolves a missing target in a disposable initialized DB.
        # The FIFO records argv from inside the kernel's read-only view.
        import tarfile

        db = root / "database"
        (db / "local").mkdir(parents=True)
        (db / "local/ALPM_DB_VERSION").write_text("9\n")
        (db / "sync").mkdir()
        with tarfile.open(db / "sync/test.db", "w:gz"):
            pass
        conf = root / "pacman.conf"
        conf.write_text(f"[options]\nDBPath = {db}\nSigLevel = Never\n[test]\n")
        for binary in ("pacman", "pacman-conf"):
            command = commands / binary
            command.unlink(missing_ok=True)
            command.write_text(
                "#!/usr/bin/python3 -IB\nimport os, sys, json\nfrom pathlib import Path\n"
                "p = Path(os.environ['FIXTURE'])\na = sys.argv[1:]\n"
                + (
                    "assert a[0:2] == ['--dbpath', str(p/'database')] and a[2] == '--gpgdir'\n"
                    "with (p/'calls').open('a') as log: print(json.dumps(['pacman', os.getcwd(), *a[4:]]), file=log)\n"
                    if binary == "pacman"
                    else ""
                )
                + f"os.execv('/usr/bin/{binary}', ['{binary}', '--config', str(p/'pacman.conf'), *a])\n"
            )
            command.chmod(0o755)
    for name in ("demo", "git-pkg") if case == "mixed" else ("demo",):
        directory = packages / name
        directory.mkdir()
        (directory / "PKGBUILD").write_text("pkgver=1\n")
        (directory / ".nvchecker.toml").write_text(
            f"[{name}]\n"
            + (
                'source="git"\nuse_commit=true\n'
                if name == "git-pkg"
                else 'source="github"\n'
            )
        )
    env.update(
        usage_apply=str(case in {"apply", "defer"}).lower(),
        usage_list_outdated=str(case == "list").lower(),
    )
    return [toolkit / ".mise/tasks/pkg/update"], env
