#!/usr/bin/env -S -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Directory provisioning and host cache refresh, using isolated distro Python."""

import grp
import os
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path


def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} not set")
    return value


def stanza() -> tuple[str, str, str]:
    name = required("REPO_NAME")
    directory = required("REPO_DIR")
    policy = required("REPO_SIG_LEVEL")
    return f"[{name}]", f"SigLevel = {policy}", f"Server = file://{directory}"


def root_command(*args):
    prefix = []
    if os.geteuid():
        if not shutil.which("sudo"):
            print("error: root privileges required; install sudo", file=sys.stderr)
            return 127
        prefix = ["sudo"]
    return subprocess.run([*prefix, *args], check=False).returncode


def create_dir(directory):
    if not os.path.isdir(directory):
        try:
            owner = pwd.getpwuid(os.geteuid()).pw_name
            group = grp.getgrgid(os.getegid()).gr_name
        except KeyError as error:
            raise ValueError("unable to resolve repository owner or group") from error
        print(f"Creating repository directory: {directory}", flush=True)
        status = root_command(
            "install", "-d", "-m", "0775", "-o", owner, "-g", group, "--", directory
        )
        if status:
            return status
    if not os.access(directory, os.W_OK):
        raise ValueError(
            f"repository directory is not writable: {directory}\n       fix its ownership/group permissions before building packages"
        )
    return 0


def refresh(repo):
    if not re.fullmatch(r"[a-zA-Z0-9_@.+-]+", repo):
        raise ValueError(f"invalid pacman repository name: {repo}")
    try:
        raw = os.fsdecode(subprocess.check_output(["pacman-conf", "DBPath"])).rstrip(
            "\n"
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError("unable to read pacman DBPath") from exc
    if not os.path.isabs(raw) or "\n" in raw:
        raise ValueError(f"invalid pacman DBPath: {raw}")
    db = Path(raw).resolve()
    if db == Path("/"):
        raise ValueError("refusing root-level pacman DBPath")
    sync = db / "sync"
    if sync.is_symlink() or (sync.exists() and not sync.is_dir()):
        raise ValueError(f"refusing unexpected pacman sync directory: {sync}")
    if root_command(
        "rm",
        "-f",
        "--",
        *(
            sync / f"{repo}.{suffix}"
            for suffix in ("db", "db.sig", "files", "files.sig")
        ),
    ):
        raise ValueError(f"failed to invalidate pacman sync database for: {repo}")
    if root_command("pacman", "-Sy", "--noconfirm"):
        raise ValueError(f"failed to refresh pacman sync database for: {repo}")
    return 0


def main(operation):
    try:
        if operation == "config":
            print(*stanza(), sep="\n")
            return 0
        if operation == "create":
            return create_dir(required("REPO_DIR"))
        if operation == "refresh-sync":
            return refresh(required("REPO_NAME"))
        raise ValueError(f"unknown repository operation: {operation}")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
