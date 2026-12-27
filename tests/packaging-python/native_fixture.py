# SPDX-License-Identifier: GPL-3.0-or-later
"""Disposable command paths, invocation logs and filesystem checks for toolkit tests."""

import json
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "tests/fixtures/native"


def link_commands(directory, worker, names):
    for name in names:
        (directory / name).symlink_to(NATIVE / worker)


def repo_commands(directory):
    link_commands(
        directory,
        "repository",
        (
            "id",
            "sudo",
            "install",
            "pacman",
            "pacman-conf",
            "repo-add",
            "repo-remove",
            "paccache",
        ),
    )


def calls(root):
    log = root / "calls"
    return (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def invoke(argv, cwd, env):
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        input="\n",
        umask=0o022,
    )


def tree(*roots):
    """Read the disposable trees without following symlinks. Include empty directories."""
    entries = {}
    for root in roots:
        for path in (root, *root.rglob("*")):
            if not path.exists() and not path.is_symlink():
                continue
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                value = path.readlink()
            elif stat.S_ISDIR(mode):
                value = None
            else:
                assert stat.S_ISREG(mode), path
                value = path.read_bytes()
            entries[path] = (stat.S_IMODE(mode), value)
    return entries


def install_repo(cwd, repo):
    args = [
        "install",
        "-d",
        "-m",
        "0775",
        "-o",
        "fixture",
        "-g",
        "fixture",
        "--",
        str(repo),
    ]
    return [
        ["id", str(cwd), "-un"],
        ["id", str(cwd), "-gn"],
        ["sudo", str(cwd), *args],
        ["install", str(cwd), *args[1:]],
    ]


def sync_files(sync, name):
    return [
        sync / f"{name}.{suffix}" for suffix in ("db", "db.sig", "files", "files.sig")
    ]
