# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture and verify inspected prune candidates inside the pinned repository."""

import os
import secrets
import sys
from contextlib import ExitStack
from pathlib import Path


def current_entries(parent):
    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def entry(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def stamp(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mode,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def remove_archives(fd, root, plans, inspected, check, *, quiet):
    # A directory fd prevents ancestor substitution. An open O_PATH descriptor
    # pins each selected inode through capture, including a symlink itself.
    with ExitStack() as stack:
        pinned = {}
        for _, _, members in plans:
            for name in members:
                handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, handle)
                pinned[name] = os.fstat(handle)
                if stamp(pinned[name]) != inspected[name]:
                    raise ValueError(f"prune candidate changed: {root / name}")
        check()
        recovery = ".prune-" + secrets.token_hex(12)
        os.mkdir(recovery, 0o700, dir_fd=fd)
        held = os.open(recovery, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        stack.callback(os.close, held)

        def captured_path(name):
            return Path(os.readlink(f"/proc/self/fd/{held}")) / name

        try:
            for name, original in pinned.items():
                if stamp(entry(fd, name)) != inspected[name]:
                    raise ValueError(f"prune candidate changed: {root / name}")
                os.rename(name, name, src_dir_fd=fd, dst_dir_fd=held)
                current = entry(held, name)
                # rename updates ctime. The pinned identity and other fields survive.
                if stamp(current)[:-1] != stamp(original)[:-1]:
                    raise ValueError(
                        f"prune candidate replaced during capture: {root / name}"
                    )
            generation = os.fstat(fd).st_ctime_ns
            check()
            for archive, reason, members in plans:
                if not quiet:
                    print(f"Removing {reason} archive: {root / archive}", flush=True)
                for name in members:
                    # A competing creation can share the directory's last timestamp.
                    if (
                        os.fstat(fd).st_ctime_ns != generation
                        or not os.path.samestat(root.stat(), os.fstat(fd))
                        or not pinned.keys().isdisjoint(current_entries(fd))
                    ):
                        raise ValueError(
                            f"repository changed during prune removal: {root}"
                        )
                    if stamp(entry(held, name))[:-1] != stamp(pinned[name])[:-1]:
                        raise ValueError(
                            f"captured entry changed: {captured_path(name)}"
                        )
                    os.unlink(name, dir_fd=held)
        finally:
            for name in current_entries(held):
                try:
                    if (
                        name not in pinned
                        or stamp(entry(held, name))[:-1] != stamp(pinned[name])[:-1]
                        or not os.path.samestat(root.stat(), os.fstat(fd))
                    ):
                        raise ValueError("identity uncertain")
                    os.link(
                        name,
                        name,
                        src_dir_fd=held,
                        dst_dir_fd=fd,
                        follow_symlinks=False,
                    )
                    os.unlink(name, dir_fd=held)
                except (ValueError, OSError) as exc:
                    print(
                        f"retained prune recovery entry: {captured_path(name)} ({exc})",
                        file=sys.stderr,
                    )
            if not current_entries(held) and os.path.samestat(
                entry(fd, recovery), os.fstat(held)
            ):
                os.rmdir(recovery, dir_fd=fd)
