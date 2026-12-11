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
    PlanError,
    Published,
    Requirement,
    candidate_index,
    parse_recipe,
    parse_spec,
    plan,
    satisfies,
)


def compare(a: str, b: str) -> int:
    a_major, b_major = (int(version.split("-")[0]) for version in (a, b))
    return (a_major > b_major) - (a_major < b_major)


@pytest.mark.parametrize(
    "raw,name,op,version",
    [
        ("openssl", "openssl", "", ""),
        ("nodejs>=22.12.0", "nodejs", ">=", "22.12.0"),
        ("electron-castlab=41.10.7+wvcus", "electron-castlab", "=", "41.10.7+wvcus"),
        ("gcc>13", "gcc", ">", "13"),
        ("cuda<12.4", "cuda", "<", "12.4"),
        ("glibc<=2.40", "glibc", "<=", "2.40"),
        ("  example >= 2:1.0-1\r\n", "example", ">=", "2:1.0-1"),
    ],
)
def test_dependency_spec(raw, name, op, version):
    assert parse_spec(raw) == Requirement(raw, name, op, version)


@pytest.mark.parametrize(
    "actual,op,expected",
    [
        ("1", "=", True),
        ("2", "=", False),
        ("2", ">", True),
        ("0", ">", False),
        ("0", "<", True),
        ("2", "<", False),
        ("0", "<=", True),
        ("1", "<=", True),
        ("2", ">=", True),
        ("0", ">=", False),
    ],
)
def test_version_constraints(actual, op, expected):
    assert satisfies(actual, parse_spec(f"demo{op}1"), compare) is expected


def test_unsupported_operator_does_not_match_published_package():
    recipe = parse_recipe(
        "/recipes/app",
        "pkgname = app\npkgver = 1\npkgrel = 1\ndepends = demo!=1",
        "x86_64",
        str,
    )
    published = Published((("demo", "1"),))
    result = plan({}, (recipe,), published, compare, host={"demo!=1": False})
    assert isinstance(result, Diagnostic)
    assert result.kind == Failure.UNSATISFIED


@pytest.mark.parametrize("result", ["unparseable", 2, OSError("comparison failed")])
def test_failed_comparison_is_not_a_mismatch(result):
    def broken(_left, _right):
        if isinstance(result, OSError):
            raise result
        return result

    assert satisfies("1", parse_spec("demo"), broken)
    for op in ("=", "<="):
        with pytest.raises(PlanError) as error:
            satisfies("1", parse_spec(f"demo{op}1"), broken)
        assert error.value.diagnostic.kind == Failure.COMPARISON
        assert error.value.diagnostic.status == 2
    published = Published((("demo", "1"), ("demo", "2")))
    diagnostic = plan({}, (), published, broken)
    assert isinstance(diagnostic, Diagnostic)
    assert (diagnostic.kind, diagnostic.status) == (Failure.COMPARISON, 2)


@pytest.mark.parametrize("versions", [("1", "0", "2"), ("2", "0", "1"), ("1", "0")])
def test_published_index_keeps_highest_version(versions):
    recipe = parse_recipe(
        "/recipes/demo", "pkgname = demo\npkgver = 2\npkgrel = 1", "x86_64", str
    )
    published = Published(tuple(("demo", version) for version in versions))
    expected = () if "2" in versions else (recipe.path,)
    assert plan(candidate_index((recipe,)), (recipe,), published, compare) == expected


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
def test_recorded_planner_contract(case, tmp_path):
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
