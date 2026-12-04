# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate task inputs before entering the leased toolkit environment."""

import os
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))
from packaging_env import package_worker
from pkg.request_file import read_requested
from repo.host import required


def main(task):
    try:
        required("PACKAGES_DIR")
        if task != "build":
            required("PACKAGES_FILE")
        required("REPO_DIR")
        if task != "plan":
            required("REPO_DB")
            required("CHROOT_DIR")
        entry = os.environ.get("usage_package")
        if task == "build":
            entries = [entry or os.getcwd()]
        elif task == "plan" and entry:
            entries = [entry]
        else:
            selection = os.environ["PACKAGES_FILE"]
            entries = read_requested(selection)
            if not entries:
                print(
                    "No packages requested."
                    if task == "plan"
                    else f"No packages listed in {selection}",
                    file=sys.stderr,
                )
                return 1
        return package_worker(
            "pkg/build.py", task, os.environ.get("usage_force") or "false", *entries
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
