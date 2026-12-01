# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay the Bash reference against deterministic, disposable fixtures."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests/fixtures/planner-contract.json").read_text())

BASH = """
set -euo pipefail
source "$1/tests/fixtures/phase6-maintenance/.mise/lib/repo.sh"
source "$1/tests/fixtures/phase6-maintenance/.mise/lib/pkg.sh"
source "$1/tests/fixtures/bash-planner.sh"
shift
export REPO_DIR="$PWD/repo" REPO_DB="$PWD/repo.db"
makepkg() { echo 'unexpected makepkg' >&2; return 97; }
pacman() { echo 'unexpected pacman' >&2; return 97; }
pkg::pacman_can_resolve() { grep -Fxq -- "$1" "$PWD/host"; }
vercmp() {
  local a="${1%%-*}" b="${2%%-*}"
  [[ "$a" =~ ^[0-9]+$ && "$b" =~ ^[0-9]+$ ]] || return 97
  if (( a < b )); then echo -1; elif (( a > b )); then echo 1; else echo 0; fi
}
pkg::plan_selected "$PWD/recipes" "$@"
pkg::print_plan
"""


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
    (directory / "host").write_text("\n".join(case.get("host", [])) + "\n")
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


def bash_result(
    case, directory: Path, toolkit: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            BASH,
            "bash",
            str(toolkit),
            str(case.get("force", False)).lower(),
            *case["selected"],
        ],
        cwd=directory,
        env={**os.environ, "LC_ALL": "C", "CARCH": "x86_64"},
        capture_output=True,
        text=True,
        check=False,
    )
