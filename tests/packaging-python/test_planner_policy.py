# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the current planner and build boundary, without historical Bash."""

import locale
import os
import sys
from pathlib import Path

import pytest
from test_repo_records import archive

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib"))
from pkg import build, planner_cli


@pytest.fixture
def planner(tmp_path, monkeypatch, capsys):
    root = tmp_path / "source tree"
    root.mkdir()
    database = tmp_path / "repo.db"
    monkeypatch.setenv("PACKAGES_DIR", str(root))
    monkeypatch.setenv("REPO_DB", str(database))
    monkeypatch.setenv("CARCH", "x86_64")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setattr(
        planner_cli,
        "native_availability",
        lambda targets: dict.fromkeys(targets, False),
    )
    # The planner fixtures supply synthetic .SRCINFO and empty PKGBUILDs.
    monkeypatch.setattr(build, "refresh", lambda directory: False)
    calls = []
    monkeypatch.setattr(build, "execute", lambda paths: calls.append(paths) or 0)

    def recipe(name, *fields, version="1", outputs=None):
        path = root / name
        path.mkdir(exist_ok=True)
        (path / "PKGBUILD").touch()
        (path / ".SRCINFO").write_text(
            "\n".join(
                [
                    f"pkgbase = {name}",
                    f"pkgver = {version}",
                    "pkgrel = 1",
                    *(f"pkgname = {output}" for output in (outputs or (name,))),
                    *fields,
                ]
            )
            + "\n"
        )
        return path

    def publish(*records):
        archive(
            database,
            [
                (
                    f"{name}-{version}/desc",
                    (
                        f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n"
                        + (
                            "%PROVIDES%\n" + "\n".join(aliases) + "\n\n"
                            if aliases
                            else ""
                        )
                    ).encode(),
                )
                for name, version, *aliases in records
            ],
        )

    def run(selected, expected, *, force=False):
        calls.clear()
        status = build.main("build", str(force).lower(), list(selected))
        output = capsys.readouterr()
        if isinstance(expected, str):
            assert status != 0 and expected in output.err
            assert not calls and not output.out
        else:
            assert status == 0, output.err
            assert not output.err
            assert calls == [tuple(str(root / name) for name in expected)]

    before = locale.setlocale(locale.LC_COLLATE)
    yield recipe, publish, run, database
    locale.setlocale(locale.LC_COLLATE, before)


def test_dependency_constraint_reaches_native_lookup(planner, monkeypatch):
    recipe, _, run, _ = planner
    recipe("app", "depends = nodejs>=22.12.0")
    seen = []

    def available(targets):
        seen.extend(targets)
        return dict.fromkeys(seen, True)

    monkeypatch.setattr(planner_cli, "native_availability", available)
    run(("app",), ("app",))
    assert set(seen) == {"nodejs>=22.12.0"}


@pytest.mark.parametrize(
    ("requirement", "satisfied"),
    [
        ("electron-castlab=40.10.6+wvcus", True),
        ("electron-castlab<41.10.7+wvcus", True),
        ("electron-castlab<=40.10.6+wvcus", True),
        ("electron-castlab=41.10.7+wvcus", True),
        ("electron-castlab>=41.10.7+wvcus", True),
        ("electron-castlab<40.10.6+wvcus", False),
        ("electron-castlab=39.0.0", False),
        ("plain-capability", True),
        ("plain-capability>=40.10.6+wvcus", False),
        ("electron40-castlab=40.10.6+wvcus", True),
    ],
)
def test_published_virtual_versions(planner, requirement, satisfied):
    recipe, publish, run, _ = planner
    publish(
        (
            "electron40-castlab",
            "40.10.6+wvcus",
            "electron-castlab=40.10.6+wvcus",
            "plain-capability",
        ),
        ("electron41-castlab", "41.10.7+wvcus", "electron-castlab=41.10.7+wvcus"),
    )
    recipe("app", f"depends = {requirement}")
    run(("app",), ("app",) if satisfied else "unresolved dependency")


def test_plan_errors_do_not_reach_executor(planner, monkeypatch):
    recipe, _, run, database = planner
    recipe("missing", "depends = missing-dep")
    recipe("good")
    recipe("cycle-a", "depends = cycle-b")
    recipe("cycle-b", "depends = cycle-a")
    run(("missing", "good"), "unresolved dependency")
    run(("cycle-a",), "dependency cycle detected")
    database.write_bytes(b"not a repository archive")

    def unexpected_read(*args):
        pytest.fail(f"read recipe after database failure: {args}")

    monkeypatch.setattr(planner_cli, "read_recipe", unexpected_read)
    run(("good",), "unable to inspect repository database")


def test_compatible_local_provider(planner):
    recipe, _, run, _ = planner
    recipe("consumer", "depends = shared>=2")
    recipe("impossible", "depends = shared>=3")
    recipe("provider-one", "provides = shared=1")
    recipe("provider-two", "provides = shared=2")
    recipe("provider-unversioned", "provides = shared")
    run(("consumer",), ("provider-two", "consumer"))
    run(("impossible",), "unresolved dependency")


def test_upper_bound_promotes_previously_skipped_recipe(planner):
    recipe, publish, run, _ = planner
    recipe("foo")
    recipe("app", "depends = foo<2")
    publish(("foo", "3-1"))
    run(("app",), ("foo", "app"))
    run(("foo", "app"), ("foo", "app"))
    publish(("foo", "1-1"))
    run(("app",), ("app",))


@pytest.mark.parametrize("partial", ["outputs", "provides", "deps", "complete"])
def test_metadata_producer_must_finish_before_planning(
    planner, tmp_path, monkeypatch, partial
):
    recipe, publish, run, _ = planner
    path = recipe("app")
    (path / ".SRCINFO").unlink()
    recipe("good")
    publish(("app", "1-1"), ("external", "1-1"))
    command = tmp_path / "makepkg"
    field = {
        "outputs": "pkgname = app",
        "provides": "provides = partial-alias=1",
        "deps": "depends = external>=1",
        "complete": "depends = external>=1",
    }[partial]
    command.write_text(
        "#!/bin/sh\n"
        '[ "$1" = --printsrcinfo ] || exit 99\n'
        "printf '%s\\n' 'pkgbase = app' 'pkgver = 1' 'pkgrel = 1' 'pkgname = app'\n"
        f"printf '%s\\n' '{field}'\n"
        f"exit {0 if partial == 'complete' else 47}\n"
    )
    command.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    if partial == "complete":
        run(("app",), (), force=False)
        run(("app",), ("app",), force=True)
    else:
        run(("app",), "unable to read recipe metadata")
        run(("good",), "unable to read recipe metadata")


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("requirement", ["libdemo", "libdemo>=1", "libdemo<2"])
def test_selected_replacements(planner, force, requirement):
    recipe, publish, run, _ = planner
    recipe("libdemo", version="2")
    recipe("app", f"depends = {requirement}")
    publish(("libdemo", "1-1"))
    run(("app",), ("app",), force=force)
    expected = (
        f"{'forced' if force else 'planned'} replacement of 'libdemo'"
        if requirement == "libdemo<2"
        else ("libdemo", "app")
    )
    for selected in (("app", "libdemo"), ("libdemo", "app")):
        run(selected, expected, force=force)


def test_transitive_incompatible_replacement(planner):
    recipe, publish, run, _ = planner
    recipe("libdemo", version="2")
    recipe("app", "depends = libdemo<2")
    recipe("needsnew", "depends = libdemo>=2")
    publish(("libdemo", "1-1"))
    for selected in (("app", "needsnew"), ("needsnew", "app")):
        run(selected, "replacement of 'libdemo'")


def test_final_order_preserves_virtual_provider_edges(planner):
    recipe, publish, run, _ = planner
    recipe("app", "depends = virtual-api")
    recipe("provider", "depends = core", "provides = virtual-api")
    recipe("core", version="2")
    publish(("core", "1-1"))
    for selected in (("app", "core"), ("core", "app")):
        run(selected, ("core", "provider", "app"))
    run(("app",), ("provider", "app"))


@pytest.mark.parametrize(
    "replacement", ["virtual-api=2", "", "other-api=1", "virtual-api=1"]
)
def test_planned_alias_replacement(planner, replacement):
    recipe, publish, run, _ = planner
    recipe("app", "depends = virtual-api<2")
    fields = (f"provides = {replacement}",) if replacement else ()
    recipe("provider", *fields, version="2")
    publish(("provider", "1-1", "virtual-api=1"))
    run(("app",), ("app",))
    expected = (
        ("provider", "app")
        if replacement == "virtual-api=1"
        else "planned replacement removes the published provider for 'virtual-api<2'"
    )
    for selected in (("app", "provider"), ("provider", "app")):
        run(selected, expected)
    publish(("provider", "1-1", "virtual-api=1"), ("backup", "1-1", "virtual-api=1"))
    run(("app", "provider"), ("app", "provider"))


@pytest.mark.parametrize("force", [False, True])
def test_split_internal_versions(planner, force):
    recipe, publish, run, _ = planner
    publish(("libdemo", "1-1"))
    recipe("split-demo", "depends = libdemo<2", version="2", outputs=("libdemo", "app"))
    run(
        ("split-demo",),
        "split-package output 'libdemo' (2-1) is incompatible",
        force=force,
    )
    recipe(
        "split-demo", "depends = libdemo>=2", version="2", outputs=("libdemo", "app")
    )
    run(("split-demo",), ("split-demo",), force=force)


@pytest.mark.parametrize("published_version", [None, "1-1", "2-1", "3-1"])
def test_virtual_provider_cannot_skip_real_output(planner, published_version):
    recipe, publish, run, _ = planner
    recipe("browser", version="2")
    recipe("consumer", "depends = browser>=2")
    records = [("legacy-browser", "3-1", "browser=3", "browser-tools=3")]
    if published_version:
        records.append(("browser", published_version))
    publish(*records)
    run(("browser",), () if published_version in ("2-1", "3-1") else ("browser",))
    run(("consumer",), ("consumer",))
    recipe("browser", version="2", outputs=("browser", "browser-tools"))
    run(("browser",), ("browser",))
    publish(*records[:1], ("browser", "2-1"), ("browser-tools", "2-1"))
    run(("browser",), ())
