# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recorded planner expectations and deterministic, disposable inputs."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests/fixtures/planner-contract.json").read_text())


def inputs(case, directory: Path) -> Path:
    recipes = directory / "recipes"
    recipes.mkdir()
    for name, values in case["recipes"].items():
        path = recipes / name
        path.mkdir()
        (path / "PKGBUILD").touch()
        fields = [
            f"pkgbase = {name}",
            *(
                []
                if any(value.startswith("pkgver = ") for value in values)
                else ["pkgver = 1"]
            ),
            "pkgrel = 1",
            *(value for value in values if value != "!pkgname"),
            *([] if "!pkgname" in values else [f"pkgname = {name.replace(' ', '-')}"]),
        ]
        (path / ".SRCINFO").write_text("\n".join(fields) + "\n")
    published = directory / "published"
    published.mkdir()
    for i, line in enumerate(case.get("published", [])):
        name, version, *aliases = line.split("\t")
        package = published / str(i)
        package.mkdir()
        desc = f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n"
        if aliases:
            desc += "%PROVIDES%\n" + "\n".join(aliases) + "\n\n"
        (package / "desc").write_text(desc)
    if case.get("published"):
        subprocess.run(
            [
                "bsdtar",
                "-cf",
                str(directory / "repo.db"),
                "-C",
                str(published),
                *sorted(os.listdir(published)),
            ],
            check=True,
        )
    return recipes
