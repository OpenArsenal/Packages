# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Provision, configure and remove a devtools build root."""

import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB / "repo"))
from host import required, root_command


@contextmanager
def temporary(*, marker=False):
    path = Path(os.fsdecode(subprocess.check_output(["mktemp"])).rstrip("\n"))
    try:
        yield path
    finally:
        subprocess.run(["rm", "-f", *(["--"] if marker else []), path], check=True)


def create(directory):
    root = directory / "root"
    conf = root / "etc/pacman.conf"
    if conf.is_file():
        print(f"Chroot already provisioned: {root}")
        return 0
    if root.exists():
        raise ValueError(f"chroot root exists but is not provisioned: {root}")

    target = directory.resolve()
    while not target.exists():
        target = target.parent
    options = subprocess.run(
        ["findmnt", "--noheadings", "--output", "OPTIONS", "--target", target],
        stdout=subprocess.PIPE,
        check=False,
    )
    if options.returncode or not options.stdout.rstrip(b"\n"):
        raise ValueError(f"unable to inspect chroot mount options: {target}")
    if b"nosuid" in options.stdout.rstrip(b"\n").split(b","):
        raise ValueError(
            f"chroot filesystem is mounted nosuid: {directory}\n       set CHROOT_BASE to a filesystem that permits setuid binaries"
        )
    if root_command("mkdir", "-p", "--", directory):
        return 1

    with temporary() as resolved:
        args = ["pacman-conf"]
        if custom := os.environ.get("CHROOT_PACMAN_CONF"):
            if not Path(custom).is_file():
                raise ValueError(f"pacman config not found: {custom}")
            args.extend(["--config", custom])
        with resolved.open("wb") as stream:
            if subprocess.run(args, stdout=stream, check=False).returncode:
                return 1
        packages = ["base-devel", "git", "archlinux-keyring"]
        if (
            subprocess.run(
                ["pacman", "-Si", "cachyos-keyring"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            == 0
        ):
            packages.append("cachyos-keyring")
        if root_command("mkarchroot", "-C", resolved, root, *packages):
            return 1
        return int(bool(root_command("install", "-m", "0644", resolved, conf)))


def enable_repo():
    directory = Path(required("CHROOT_DIR"))
    name, repo, db, policy = (
        required(k) for k in ("REPO_NAME", "REPO_DIR", "REPO_DB", "REPO_SIG_LEVEL")
    )
    conf = directory / "root/etc/pacman.conf"
    if not Path(db).exists() or not conf.is_file():
        return 0
    header = os.fsencode(f"[{name}]")
    sections = []
    other = []
    active = False
    lines = conf.read_bytes().split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    for line in lines:
        if line == header:
            sections.append([])
            active = True
        elif re.fullmatch(rb"\[[^]]+\]\s*", line):
            active = False
        if active:
            if re.match(rb"\s*(SigLevel|Server)\s*=", line):
                sections[-1].append(line)
        else:
            other.append(line)
    if len(sections) == 1 and sorted(sections[0]) == sorted(
        map(os.fsencode, (f"SigLevel = {policy}", f"Server = file://{repo}"))
    ):
        return 0
    with temporary() as tmp:
        with tmp.open("wb") as stream:
            for line in other:
                stream.write(line + b"\n")
            stream.write(b"\n")
            stream.flush()
            if subprocess.run(
                [LIB.parent / "tasks/repo/config"], stdout=stream, check=False
            ).returncode:
                return 1
        return int(bool(root_command("install", "-m", "0644", tmp, conf)))


def destroy(raw):
    if raw in ("/", "."):
        raise ValueError(f"refusing to delete CHROOT_DIR={raw}")
    base = Path(required("CHROOT_BASE")).resolve()
    directory = Path(raw)
    target = directory.resolve()
    if base == Path("/") or target.parent != base or directory.is_symlink():
        raise ValueError(f"refusing unsafe CHROOT_DIR: {raw}")
    for key in ("REPO_DIR", "REPO_DB"):
        if path := os.environ.get(key):
            protected = Path(path).resolve()
            if protected.is_relative_to(target) or target.is_relative_to(protected):
                raise ValueError(f"chroot overlaps published repository data: {path}")
    mounts = subprocess.run(
        ["findmnt", "--list", "--raw", "--noheadings", "--output", "TARGET"],
        stdout=subprocess.PIPE,
        check=False,
    )
    if mounts.returncode or not mounts.stdout.rstrip(b"\n"):
        raise ValueError(f"unable to inspect mounts before deleting: {target}")
    for line in mounts.stdout.split(b"\n"):
        decoded = re.sub(
            rb"\\x([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), line
        )
        mount = Path(os.fsdecode(decoded))
        if mount.is_relative_to(target):
            raise ValueError(f"refusing to delete chroot containing a mount: {mount}")
    return root_command("rm", "-rf", "--one-file-system", "--", target)


def main(operation):
    try:
        raw = required("CHROOT_DIR")
        directory = Path(raw)
        if operation == "destroy":
            return destroy(raw)
        if operation == "create":
            return create(directory)
        root = directory / "root"
        if not (root / "etc/pacman.conf").is_file():
            raise ValueError(f"chroot is not provisioned: {root}")
        return root_command("arch-nspawn", root, "pacman", "-Syu", "--noconfirm")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
