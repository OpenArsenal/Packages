#!/usr/bin/env -S -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import errno
import os
import shutil
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Target:
    recipe: str
    path: str
    owner: os.stat_result
    logs: os.stat_result


def discover(root, path):
    targets = []
    # Finish the entire scan before allowing any deletion.
    with os.scandir(root) as recipes:
        for recipe in recipes:
            if not recipe.is_dir(follow_symlinks=False):
                continue
            with directory(recipe.name, root) as parent, os.scandir(parent) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    metadata = entry.stat(follow_symlinks=False)
                    if entry.name == "logs" and stat.S_ISDIR(metadata.st_mode):
                        name = os.path.join(path, recipe.name, "logs")
                        targets.append(
                            Target(recipe.name, name, os.fstat(parent), metadata)
                        )
    return targets


def remove(root, target):
    failed = False

    def report_error(_operation, path, error):
        nonlocal failed
        if isinstance(error, FileNotFoundError) or (
            failed and error.errno == errno.ENOTEMPTY
        ):
            return
        failed = True
        display = os.path.join(os.path.dirname(target.path), path)
        print(f"error: cannot remove {display!r}: {error.strerror}", file=sys.stderr)

    try:
        with directory(target.recipe, root) as parent:
            if not os.path.samestat(target.owner, os.fstat(parent)):
                raise OSError("recipe directory replaced during cleanup")
            logs = os.stat("logs", dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(target.logs, logs):
                raise OSError("log directory replaced during cleanup")
            shutil.rmtree("logs", dir_fd=parent, onexc=report_error)
    except FileNotFoundError:
        return False
    except OSError as error:
        print(f"error: unable to remove {target.path}: {error}", file=sys.stderr)
        return True
    return failed


def clean(path, force):
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        print("No package build logs found.")
        return 0
    with directory(path) as root:
        targets = discover(root, path)
        if not targets:
            print("No package build logs found.")
            return 0
        for target in targets:
            print(target.path)
        if not force:
            print("Preview only. Re-run with --force to remove these log directories.")
            return 0
        failed = False
        for target in targets:
            failed |= remove(root, target)
        return int(failed)


def main():
    path = os.environ.get("PACKAGES_DIR")
    if not path:
        print("error: PACKAGES_DIR not set", file=sys.stderr)
        return 1
    try:
        return clean(path, os.environ.get("usage_force") == "true")
    except OSError as error:
        print(
            f"error: unable to enumerate package build logs in {path}: {error}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
