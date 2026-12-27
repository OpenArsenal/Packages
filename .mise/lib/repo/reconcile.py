# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconcile a complete recipe output catalog with the published database."""

import locale
import os
import stat
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo.host import refresh, required
from repo.publication import flag, native_write, recipe_outputs
from repo.records import read_packages


def desired_outputs(directory):
    if not directory.is_dir() or not os.access(directory, os.R_OK | os.X_OK):
        raise ValueError(f"package source directory missing or unreadable: {directory}")
    catalog_stamp = directory.stat()
    desired = set()
    for recipe in sorted(directory.iterdir(), key=lambda p: locale.strxfrm(p.name)):
        if recipe.name.startswith("."):
            continue
        build = recipe / "PKGBUILD"
        try:
            mode = build.stat().st_mode
        except FileNotFoundError, NotADirectoryError:
            if build.is_symlink():
                raise
            continue
        if not stat.S_ISREG(mode):
            continue
        try:
            outputs = recipe_outputs(recipe)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise ValueError(
                f"missing or unreadable package outputs: {recipe}"
            ) from exc
        if not outputs:
            raise ValueError(f"missing or unreadable package outputs: {recipe}")
        desired.update(outputs)
    current = directory.stat()
    if (
        not os.path.samestat(current, catalog_stamp)
        or current.st_ctime_ns != catalog_stamp.st_ctime_ns
    ):
        raise ValueError(
            f"package source directory changed during inspection: {directory}"
        )
    if not desired:
        raise ValueError(f"no PKGBUILD recipes found in: {directory}")
    return desired


def stale_names(desired, published):
    return sorted({p.name for p in published} - desired, key=locale.strxfrm)


def main():
    try:
        locale.setlocale(locale.LC_COLLATE, "")
        directory, db, repo = (
            required("PACKAGES_DIR"),
            required("REPO_DB"),
            required("REPO_NAME"),
        )
        try:
            os.lstat(db)
        except FileNotFoundError:
            print(f"Repository database does not exist yet: {db}")
            return 0
        desired = desired_outputs(Path(directory))
        try:
            records = read_packages(Path(db), missing_ok=False)
        except (ValueError, OSError) as exc:
            raise ValueError(f"unable to read repository database: {db}") from exc
        stale = stale_names(desired, records)
        if not stale:
            print("Repository database already matches packages/.")
            return 0
        if flag("dry_run"):
            print(*stale, sep="\n")
            return 0
        print("Removing stale repository entries:", flush=True)
        for name in stale:
            print(f"  {name}", flush=True)
        status = native_write("repo-remove", db, stale)
        if not status and flag("refresh_sync"):
            return refresh(repo)
        return status
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
