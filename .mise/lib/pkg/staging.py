# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy working-tree recipe inputs into a private candidate directory."""

import os
import subprocess
from pathlib import Path

METADATA = ("PKGBUILD", ".SRCINFO", ".nvchecker.toml")


def stage_recipe(directory: Path, stage: Path) -> None:
    for name in METADATA:
        if (directory / name).is_symlink():
            raise ValueError(
                f"refusing to stage symlinked recipe metadata: {directory / name}"
            )
    stage.mkdir(parents=True, exist_ok=True)
    git = subprocess.run(
        ["git", "-C", directory, "rev-parse", "--is-inside-work-tree"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if git.returncode:
        subprocess.run(["cp", "-a", "--", f"{directory}/.", stage], check=True)
        return

    paths = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            ".",
        ],
        cwd=directory,
    )
    # A recipe may itself be ignored. Always include its metadata.
    names = {os.fsdecode(raw) for raw in paths.split(b"\0") if raw}
    names.update(name for name in METADATA if (directory / name).is_file())
    files = sorted(name for name in names if os.path.lexists(directory / name))
    # Keep GNU cp's attribute and symlink handling while bounding argv size.
    for start in range(0, len(files), 64):
        batch = files[start : start + 64]
        subprocess.run(
            ["cp", "-a", "--no-preserve=links", "--parents", "--", *batch, stage],
            cwd=directory,
            check=True,
        )
