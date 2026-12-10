# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import errno
import locale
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


def discover(root, path):
    targets = []
    errors = []
    with os.scandir(root) as recipes:
        for recipe in recipes:
            location = os.path.join(path, recipe.name)
            try:
                if not recipe.is_dir(follow_symlinks=False):
                    continue
                with (
                    directory(recipe.name, root) as parent,
                    os.scandir(parent) as entries,
                ):
                    for entry in entries:
                        try:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            # find inspects directories at depth two even if
                            # their name excludes them from the output.
                            metadata = entry.stat(follow_symlinks=False)
                            if entry.name == "logs" and stat.S_ISDIR(metadata.st_mode):
                                targets.append(
                                    Target(recipe.name, os.fstat(parent), metadata)
                                )
                        except OSError as error:
                            error.filename = os.path.join(location, entry.name)
                            errors.append(error)
            except OSError as error:
                error.filename = location
                errors.append(error)
    return targets, errors


def remove(parent, name):
    failed = False

    def report_error(_operation, path, error):
        nonlocal failed
        if isinstance(error, FileNotFoundError) or (
            failed and error.errno == errno.ENOTEMPTY
        ):
            return
        failed = True
        display = os.path.join(os.path.dirname(name), path)
        quote = '"' if "'" in display else "'"
        print(
            f"rm: cannot remove {quote}{display}{quote}: {error.strerror}",
            file=sys.stderr,
        )

    shutil.rmtree("logs", dir_fd=parent, onexc=report_error)
    return failed


def clean(path, force):
    metadata = os.lstat(path)
    if stat.S_ISDIR(metadata.st_mode):
        with directory(path) as root:
            targets, errors = discover(root, path)
            if errors:
                return scan_failure(path, errors)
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
                            failed |= remove(parent, name)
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
        return scan_failure(path, [error])


def scan_failure(path, errors):
    c_locale = locale.setlocale(locale.LC_MESSAGES, "") in ("C", "POSIX")
    for error in errors:
        display = error.filename or path
        if c_locale:
            display = "'" + display.replace("'", "\\'") + "'"
        else:
            display = f"‘{display}’"
        print(f"find: {display}: {error.strerror}", file=sys.stderr)
    print(f"error: unable to enumerate package build logs in: {path}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
