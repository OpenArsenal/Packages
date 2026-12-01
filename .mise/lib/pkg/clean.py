# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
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
    owner: os.stat_result
    logs: os.stat_result


def discover(root):
    targets = []
    with os.scandir(root) as recipes:
        for recipe in recipes:
            if not recipe.is_dir(follow_symlinks=False):
                continue
            with directory(recipe.name, root) as parent, os.scandir(parent) as entries:
                for entry in entries:
                    if entry.name == "logs" and entry.is_dir(follow_symlinks=False):
                        targets.append(
                            Target(
                                recipe.name,
                                os.fstat(parent),
                                entry.stat(follow_symlinks=False),
                            )
                        )
    return targets


def clean(path, force):
    metadata = os.lstat(path)
    if stat.S_ISDIR(metadata.st_mode):
        with directory(path) as root:
            targets = discover(root)
            if targets:
                paths = [os.path.join(path, t.recipe, "logs") for t in targets]
                for name in paths:
                    print(name)
                if not force:
                    print(
                        "Preview only. Re-run with --force to remove these log directories."
                    )
                    return 0
                failed = False
                for target, name in zip(targets, paths, strict=True):
                    try:
                        with directory(target.recipe, root) as parent:
                            if not os.path.samestat(
                                target.owner, os.fstat(parent)
                            ) or not os.path.samestat(
                                target.logs,
                                os.stat("logs", dir_fd=parent, follow_symlinks=False),
                            ):
                                raise OSError("directory replaced during cleanup")
                            shutil.rmtree("logs", dir_fd=parent)
                    except FileNotFoundError:
                        continue
                    except OSError as error:
                        print(
                            f"error: unable to remove {name}: {error}", file=sys.stderr
                        )
                        failed = True
                return int(failed)
    print("No package build logs found.")
    return 0


def main():
    path = os.environ.get("PACKAGES_DIR")
    if not path:
        print("error: PACKAGES_DIR not set", file=sys.stderr)
        return 1
    try:
        return clean(path, os.environ.get("usage_force") == "true")
    except OSError as error:
        print(f"find: ‘{error.filename or path}’: {error.strerror}", file=sys.stderr)
        print(
            f"error: unable to enumerate package build logs in: {path}", file=sys.stderr
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
