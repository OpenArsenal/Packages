# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay repository operations against a pre-cutover Bash checkout."""

import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
from itertools import groupby
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "tests/fixtures/phase7-repo"
CASES = {
    "create": ("existing", "missing"),
    "refresh-sync": ("sync", "sync-failure"),
    "update": ("preview", "apply", "publish-failure", "named", "glob", "empty-apply"),
    "clean": ("preview", "apply", "split", "invalid-recipe"),
    "prune": ("preview", "apply", "quiet", "links"),
}


def batched_archive_calls(calls):
    """Translate frozen publication traces to batched queries and skip singleton sorts."""
    expected = []
    for query, group in groupby(
        (call for call in calls if call[0] != "sort"),
        lambda call: call[0] == "pacman" and call[2:4] == ["-Qp", "--"],
    ):
        if query:
            rows = list(group)
            paths = dict.fromkeys(
                str(Path(cwd) / target) if target.startswith("./") else target
                for _, cwd, _, _, target in rows
            )
            expected.append([*rows[0][:4], *paths])
        else:
            expected.extend(group)
    return expected


def observe(task, case, root, toolkit):
    root.mkdir(exist_ok=True)
    commands = root / "bin"
    commands.mkdir()
    for name in (
        "id",
        "sudo",
        "install",
        "pacman",
        "pacman-conf",
        "repo-add",
        "repo-remove",
        "paccache",
    ):
        (commands / name).symlink_to(REFERENCE / "mock-native")
    repo = root / "repo"
    db = repo / "custom.db"
    archive = "kept-1-1-any.pkg.tar.gz"
    if case not in ("missing", "empty-apply"):
        repo.mkdir()
        with tarfile.open(db, "w") as stream:
            data = f"%NAME%\nkept\n\n%VERSION%\n1-1\n\n%FILENAME%\n{archive}\n".encode()
            entry = tarfile.TarInfo("kept/desc")
            entry.size = len(data)
            stream.addfile(entry, io.BytesIO(data))
        for name in (
            archive,
            "other-1-1-any.pkg.tar.gz",
            "other-1-1-any.pkg.tar.gz.sig",
        ):
            (repo / name).write_text(name)
        if case in ("named", "glob"):
            (repo / "kept-2-1-any.pkg.tar.gz").touch()
            (repo / "kept-extra-1-1-any.pkg.tar.gz").touch()
        elif case == "links":
            (repo / archive).rename(repo / "backing.pkg.tar.gz")
            (repo / archive).symlink_to("middle.pkg.tar.gz")
            (repo / "middle.pkg.tar.gz").symlink_to("backing.pkg.tar.gz")
    sync = root / "host/sync"
    sync.mkdir(parents=True)
    for suffix in ("db", "db.sig", "files", "files.sig", "dbg.db"):
        (sync / ("custom." + suffix)).touch()
    recipe = root / "recipes/renamed"
    recipe.mkdir(parents=True)
    (recipe / "PKGBUILD").touch()
    (recipe / ".SRCINFO").write_text("pkgname = wanted\n")
    if case == "split":
        (recipe / ".SRCINFO").write_text(
            "pkgbase = renamed\npkgname = kept\npkgname = wanted\n"
        )
    elif case == "invalid-recipe":
        (recipe / ".SRCINFO").write_text("pkgbase = renamed\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("usage_")}
    env.update(
        PATH=f"{commands}:/usr/bin",
        FIXTURE=str(root),
        CASE=case,
        REPO_DIR=str(repo),
        REPO_NAME="custom",
        REPO_DB=str(db),
        PACKAGES_DIR=str(recipe.parent),
        LC_ALL="C",
        usage_package={"named": "kept", "glob": "kept-*.pkg.tar.gz"}.get(case, ""),
        usage_quiet=str(case == "quiet").lower(),
        usage_dry_run=str(case == "preview").lower(),
        usage_new="true",
        usage_include_sigs="true",
        usage_prevent_downgrade="true",
    )
    result = subprocess.run(
        [toolkit / ".mise/tasks/repo" / task],
        cwd=root,
        env=env,
        capture_output=True,
        check=False,
    )

    def norm(value):
        return value.replace(str(root), "<fixture>")

    calls = root / "calls"
    files = {}
    for path in [repo, *repo.glob("*"), *sync.iterdir()]:
        if path.exists() or path.is_symlink():
            mode = path.lstat().st_mode
            content = (
                os.readlink(path)
                if path.is_symlink()
                else hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file()
                else ""
            )
            files[str(path.relative_to(root))] = [stat.S_IMODE(mode), content]
    return {
        "out": norm(os.fsdecode(result.stdout)),
        "err": norm(os.fsdecode(result.stderr)),
        "status": result.returncode,
        "calls": [
            json.loads(norm(line))
            for line in (calls.read_text().splitlines() if calls.exists() else [])
        ],
        "files": files,
    }


@pytest.mark.parametrize(
    "task,case", [(t, c) for t, cases in CASES.items() for c in cases]
)
def test_frozen_repo(task, case, tmp_path):
    expected = json.loads((REFERENCE / "observations.json").read_text())
    assert observe(task, case, tmp_path, REFERENCE) == expected[f"{task}/{case}"]


@pytest.mark.parametrize(
    "task,case",
    [(t, c) for t in CASES for c in CASES[t]],
)
def test_public_repo(task, case, tmp_path):
    expected = json.loads((REFERENCE / "observations.json").read_text())[
        f"{task}/{case}"
    ]
    actual = observe(task, case, tmp_path, ROOT)
    if case == "empty-apply":
        assert (
            actual["status"] == 1
            and "repo" not in actual["files"]
            and not actual["calls"]
        )
    else:
        if task == "update":
            expected["calls"] = batched_archive_calls(expected["calls"])
        assert actual == expected
