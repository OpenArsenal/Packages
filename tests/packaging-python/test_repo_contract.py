# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise repository tasks against disposable archives and sync data."""

import os

import pytest
from native_fixture import (
    ROOT,
    calls,
    install_repo,
    invoke,
    repo_commands,
    sync_files,
    tree,
)
from repo_fixture import archive


@pytest.fixture
def repository(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    repo_commands(commands)
    return tmp_path


def run(root, task, case):
    commands = root / "bin"
    repo = root / "repo"
    db = repo / "custom.db"
    kept = repo / "kept-1-1-any.pkg.tar.gz"
    if case not in ("missing", "empty-apply"):
        repo.mkdir()
        data = f"%NAME%\nkept\n\n%VERSION%\n1-1\n\n%FILENAME%\n{kept.name}\n".encode()
        archive(db, [("kept/desc", data)])
        for name in (
            kept.name,
            "other-1-1-any.pkg.tar.gz",
            "other-1-1-any.pkg.tar.gz.sig",
        ):
            (repo / name).write_text(name)
        if case in ("named", "glob"):
            (repo / "kept-2-1-any.pkg.tar.gz").touch()
            (repo / "kept-extra-1-1-any.pkg.tar.gz").touch()
        elif case == "links":
            kept.rename(repo / "backing.pkg.tar.gz")
            kept.symlink_to("middle.pkg.tar.gz")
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
    expected = state(root)
    result = invoke([ROOT / ".mise/tasks/repo" / task], root, env)
    return result, calls(root), expected


def state(root):
    return tree(root / "repo", root / "host/sync", root / "recipes")


@pytest.mark.parametrize("case", ["existing", "missing"])
def test_create(repository, case):
    repo = repository / "repo"
    result, log, expected = run(repository, "create", case)
    assert result.returncode == 0 and not result.stderr
    if case == "missing":
        assert result.stdout == f"Creating repository directory: {repo}\n"
        assert log == install_repo(repository, repo)
        expected[repo] = (0o775, None)
    else:
        assert not result.stdout and not log
    assert state(repository) == expected


@pytest.mark.parametrize("case", ["sync", "sync-failure"])
def test_refresh_only_removes_target_sync_files(repository, case):
    result, log, expected = run(repository, "refresh-sync", case)
    files = sync_files(repository / "host/sync", "custom")
    cwd = str(repository)
    assert log == [
        ["pacman-conf", cwd, "DBPath"],
        ["sudo", cwd, "rm", "-f", "--", *map(str, files)],
        ["sudo", cwd, "pacman", "-Sy", "--noconfirm"],
        ["pacman", cwd, "-Sy", "--noconfirm"],
    ]
    assert not result.stdout
    if case == "sync-failure":
        assert result.returncode == 1
        assert (
            result.stderr
            == "error: failed to refresh pacman sync database for: custom\n"
        )
    else:
        assert result.returncode == 0 and not result.stderr
    for path in files:
        del expected[path]
    assert state(repository) == expected


@pytest.mark.parametrize(
    "case", ["preview", "apply", "publish-failure", "named", "glob"]
)
def test_update_checks_candidates_and_publishes_newest(repository, case):
    result, log, expected = run(repository, "update", case)
    repo = repository / "repo"
    kept = str(repo / "kept-1-1-any.pkg.tar.gz")
    other = str(repo / "other-1-1-any.pkg.tar.gz")
    latest = str(repo / "kept-2-1-any.pkg.tar.gz")
    extra = str(repo / "kept-extra-1-1-any.pkg.tar.gz")
    selected = [kept, other]
    candidates = selected
    if case in ("named", "glob"):
        candidates = [kept, latest, extra]
        selected = [latest] if case == "named" else [latest, extra]
    query, *publish = log
    assert query == [
        "pacman",
        str(repo if case == "named" else repository),
        "-Qp",
        "--",
        *candidates,
    ]
    assert result.returncode == (42 if case == "publish-failure" else 0)
    assert not result.stderr
    if case == "preview":
        assert result.stdout == f"{kept}\n{other}\n"
        assert not publish
    else:
        assert not result.stdout
        assert publish == [
            ["repo-add", str(repository), "--help"],
            [
                "repo-add",
                str(repository),
                "--wait-for-lock",
                "--new",
                "--prevent-downgrade",
                "--include-sigs",
                str(repo / "custom.db"),
                *selected,
            ],
        ]
    assert state(repository) == expected


def test_empty_apply_leaves_repository_absent(repository):
    result, log, expected = run(repository, "update", "empty-apply")
    assert result.returncode == 1
    assert not log and not (repository / "repo").exists()
    assert state(repository) == expected


@pytest.mark.parametrize("case", ["preview", "apply", "split", "invalid-recipe"])
def test_clean_obeys_recipe_outputs(repository, case):
    result, log, expected = run(repository, "clean", case)
    assert result.returncode == (1 if case == "invalid-recipe" else 0)
    assert result.stderr == (
        f"error: missing or unreadable package outputs: {repository}/recipes/renamed\n"
        if case == "invalid-recipe"
        else ""
    )
    assert (
        result.stdout
        == {
            "preview": "kept\n",
            "apply": "Removing stale repository entries:\n  kept\n",
            "split": "Repository database already matches packages/.\n",
            "invalid-recipe": "",
        }[case]
    )
    if case == "apply":
        assert log == [
            ["repo-remove", str(repository), "--help"],
            [
                "repo-remove",
                str(repository),
                "--wait-for-lock",
                str(repository / "repo/custom.db"),
                "kept",
            ],
        ]
    else:
        assert not log
    assert state(repository) == expected


@pytest.mark.parametrize("case", ["preview", "apply", "quiet", "links"])
def test_prune_preserves_indexed_archives_and_link_targets(repository, case):
    result, log, expected = run(repository, "prune", case)
    repo = repository / "repo"
    orphan = repo / "other-1-1-any.pkg.tar.gz"
    signature = orphan.with_name(orphan.name + ".sig")
    assert result.returncode == 0 and not result.stderr
    assert log == [
        ["paccache", str(repository), "-d", "-v", "-c", str(repo), "-k", "2"],
        ["pacman", str(repository), "-Qp", "--", str(orphan)],
    ]
    if case == "preview":
        assert result.stdout == f"{orphan}\n{signature}\n"
    else:
        assert result.stdout == (
            "" if case == "quiet" else f"Removing unindexed archive: {orphan}\n"
        )
        del expected[orphan], expected[signature]
    assert state(repository) == expected
