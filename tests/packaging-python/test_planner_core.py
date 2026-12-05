# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import locale
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from planner_reference import CASES, inputs

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib/pkg"))

from planner_core import (
    Diagnostic,
    Failure,
    NeedHost,
    Published,
    candidate_index,
    parse_recipe,
    parse_spec,
    plan,
)


def compare(a: str, b: str) -> int:
    a_major, b_major = (int(version.split("-")[0]) for version in (a, b))
    return (a_major > b_major) - (a_major < b_major)


def fixtures(case, directory: Path):
    root = inputs(case, directory)
    recipes = tuple(
        parse_recipe(
            str(path), (path / ".SRCINFO").read_text(), "x86_64", locale.strxfrm
        )
        for path in sorted(root.iterdir())
    )
    entries = [line.split("\t") for line in case.get("published", [])]
    published = Published(
        tuple((name, version) for name, version, *_ in entries),
        tuple(
            (parse_spec(alias), name)
            for name, _, *aliases in entries
            for alias in aliases
        ),
    )
    index = candidate_index(recipes)
    selected = tuple(index[name][0] for name in case["selected"])
    return root, recipes, index, selected, published


@pytest.mark.parametrize("case", CASES, ids=[case["case"] for case in CASES])
def test_frozen_bash_contract(case, tmp_path):
    root, recipes, index, selected, published = fixtures(case, tmp_path)
    host = {
        dep.raw: dep.raw in case.get("host", [])
        for recipe in recipes
        for dep in recipe.requires
    }
    first = plan(index, selected, published, compare, force=case.get("force", False))
    result = (
        plan(
            index,
            selected,
            published,
            compare,
            force=case.get("force", False),
            host=host,
        )
        if isinstance(first, NeedHost)
        else first
    )
    if case["case"] == "forced recipe with missing output baseline gap":
        assert isinstance(result, Diagnostic)
        assert result.kind == Failure.METADATA
        assert result.message == f"error: package declares no valid outputs: {root}/app"
        return
    if case["status"]:
        assert isinstance(result, Diagnostic)
        assert (result.status, result.message + "\n") == (
            case["status"],
            case["stderr"].replace("{root}", str(root)),
        )
    else:
        assert isinstance(result, tuple)
        assert "".join(f"{Path(path).name}\t{path}\n" for path in result) == case[
            "stdout"
        ].replace("{root}", str(root))


def test_native_error_is_not_a_local_fallback(tmp_path):
    case = next(case for case in CASES if case["case"].startswith("missing native"))
    _, _, index, selection, published = fixtures(case, tmp_path)
    failure = Diagnostic(Failure.NATIVE, "error: incomplete host sync cache")
    assert isinstance(plan(index, selection, published, compare), NeedHost)
    assert plan(index, selection, published, compare, host={"foo": False}) == (
        str(tmp_path / "recipes/foo"),
        str(tmp_path / "recipes/app"),
    )
    assert plan(index, selection, published, compare, host={"foo": failure}) == failure


def test_split_and_arch_union():
    recipe = parse_recipe(
        "/recipes/split",
        "pkgbase = split\npkgver = 22.1\npkgrel = 3\nepoch = 2\n"
        "depends = base\n\tdepends_x86_64 = arch\n\tdepends_aarch64 = wrong\n"
        "pkgname = one\n\tdepends = base\n\tmakedepends = linker\n"
        "pkgname = two\n\tcheckdepends = checks\n\tprovides_x86_64 = virtual=1\n",
        "x86_64",
        lambda value: value,
    )
    assert recipe.version == "2:22.1-3"
    assert recipe.outputs == ("one", "two")
    assert tuple(req.name for req in recipe.requires) == (
        "arch",
        "base",
        "checks",
        "linker",
    )
    assert recipe.provides == (parse_spec("virtual=1"),)


def test_candidate_passes_are_not_catalog_order():
    first = parse_recipe(
        "/catalog/first", "pkgname = api\npkgver = 1\npkgrel = 1", "x86_64", str
    )
    directory = parse_recipe(
        "/catalog/api", "pkgname = dir-out\npkgver = 1\npkgrel = 1", "x86_64", str
    )
    alias = parse_recipe(
        "/catalog/alias", "pkgname = alias\nprovides = api=2", "x86_64", str
    )
    assert candidate_index((first, directory, alias))["api"] == (
        directory,
        first,
        alias,
    )


@settings(database=None, max_examples=40)
@given(st.integers(1, 16), st.data())
def test_dag_order_is_deterministic_and_respects_edges(count, data):
    pairs = data.draw(
        st.sets(st.tuples(st.integers(0, count - 1), st.integers(0, count - 1)))
    )
    paths = [f"/recipes/p{i}" for i in range(count)]
    recipes = tuple(
        parse_recipe(
            path,
            f"pkgname = p{i}\npkgver = 1\npkgrel = 1\n"
            + "\n".join(
                f"depends = p{j}" for a, j in sorted(pairs) if a == i and j < i
            ),
            "x86_64",
            str,
        )
        for i, path in enumerate(paths)
    )
    host = {req.raw: False for recipe in recipes for req in recipe.requires}
    index = candidate_index(recipes)
    chosen = tuple(reversed(recipes))
    result = plan(index, chosen, Published(), compare, host=host)
    assert isinstance(result, tuple)
    assert result == plan(index, chosen, Published(), compare, host=host)
    assert set(result) == set(paths) and len(result) == count
    positions = {path: i for i, path in enumerate(result)}
    assert all(positions[paths[j]] < positions[paths[i]] for i, j in pairs if j < i)
