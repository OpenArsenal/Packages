#!/usr/bin/env -S -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Import shallow packaging clones as data, with recoverable directory replacement."""

import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def sources(package: str, source: str) -> tuple[str, tuple[str, ...]]:
    package = package.removesuffix("/")
    name = package.rsplit("/", 1)[-1].removesuffix(".git")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9@._+-]*", name):
        raise ValueError(f"Invalid package name: {name}")
    arch = f"https://gitlab.archlinux.org/archlinux/packaging/packages/{name}.git"
    aur = f"https://aur.archlinux.org/{name}.git"
    if package.startswith("https://archlinux.org/packages/"):
        return name, (arch,)
    if package.startswith("https://"):
        return name, (package,)
    return name, {"aur": (aur,), "archlinux": (arch,), "auto": (aur, arch)}.get(
        source, ()
    )


def entry(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def unchanged(before, after) -> bool:
    if before is None or after is None:
        return before is after
    return os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns


def move_exact(source: Path, target: Path) -> bool:
    try:
        proc = subprocess.run(["mv", "-nT", "--", source, target], check=False)
    except OSError as exc:
        print(f"error: unable to move {source} to {target}: {exc}", file=sys.stderr)
        return False
    return proc.returncode == 0 and not os.path.lexists(source)


def discard(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def import_one(destination: Path, package: str, source: str, force: bool) -> None:
    name, urls = sources(package, source)
    target = destination / name
    original = entry(target)
    if original is not None and not force:
        raise ValueError(f"{target} already exists; use --force to replace it.")
    stage = Path(tempfile.mkdtemp(dir=destination, prefix=".import."))
    backup = None
    try:
        for url in urls:
            proc = subprocess.run(
                ["git", "clone", "--depth", "1", "--", url, stage], check=False
            )
            if not proc.returncode:
                break
            discard(stage)
        else:
            raise ValueError(f"Could not import a regular PKGBUILD for {name}.")
        recipe = entry(stage / "PKGBUILD")
        if recipe is None or not stat.S_ISREG(recipe.st_mode):
            raise ValueError(f"Could not import a regular PKGBUILD for {name}.")
        discard(stage / ".git")

        current = entry(target)
        if original is None and current is not None:
            raise ValueError(f"{target} appeared during import; not replacing it.")
        if not unchanged(original, current):
            raise ValueError(f"{target} changed during import; not replacing it.")
        if current is not None:
            backup = Path(tempfile.mkdtemp(dir=destination, prefix=".import-backup."))
            saved = backup / "original"
            subprocess.run(["mv", "-T", "--", target, saved], check=True)
            # The target can be swapped between lstat and the move. Rename itself
            # changes ctime, so verify the identity at its new location.
            if not os.path.samestat(current, saved.lstat()):
                move_exact(saved, target)
                raise ValueError(f"{target} changed during import; not replacing it.")
        if not move_exact(stage, target):
            print(
                f"error: unable to install imported recipe: {target}", file=sys.stderr
            )
            if backup is not None:
                move_exact(backup / "original", target)
            raise SystemExit(1)
        if backup is not None:
            subprocess.run(["rm", "-rf", "--one-file-system", "--", backup], check=True)
            backup = None
        print(f"Imported {name} -> {target}", flush=True)
    finally:
        try:
            if os.path.lexists(stage):
                discard(stage)
        finally:
            if backup is not None and os.path.lexists(backup):
                if os.path.lexists(backup / "original"):
                    print(
                        f"error: original recipe retained at: {backup / 'original'}",
                        file=sys.stderr,
                    )
                else:
                    backup.rmdir()


def interrupt(number, _frame):
    raise SystemExit(128 + number)


def main() -> int:
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        try:
            packages = shlex.split(os.environ.get("usage_packages", ""))
        except ValueError:
            raise ValueError("error: unable to decode task arguments") from None
        if not packages:
            raise ValueError("Provide at least one package name or URL")
        root = (
            os.environ.get("PKGBUILDS_ROOT")
            or os.environ.get("MISE_CONFIG_ROOT")
            or Path(__file__).resolve().parents[3]
        )
        directory = Path(os.environ.get("PACKAGES_DIR") or Path(root) / "packages")
        directory.mkdir(parents=True, exist_ok=True)
        for package in packages:
            import_one(
                directory,
                package,
                os.environ.get("usage_source") or "auto",
                os.environ.get("usage_force") == "true",
            )
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        return exc.returncode if exc.returncode > 0 else 128 - exc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
