#!/usr/bin/env -S -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB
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
        if task not in ("plan", "build", "build-selected"):
            raise ValueError(f"unknown build operation: {task}")
        required("PACKAGES_DIR")
        if task != "build":
            required("PACKAGES_FILE")
        required("REPO_DIR")
        if task != "plan":
            required("REPO_DB")
            required("CHROOT_DIR")
        entry = os.environ.get("usage_package")
        if task == "build" or (task == "plan" and entry):
            entries = [entry or os.getcwd()]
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


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
