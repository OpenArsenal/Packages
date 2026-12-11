# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import sys
from pathlib import Path

import pyalpm
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib/pkg"))
from installed_check import Row, compare, recipe_rows, report


@pytest.mark.parametrize(
    ("name", "current", "latest", "status"),
    [
        ("plain", "3:1.0-2", "v2.0", "outdated"),
        ("plain", "2.0-1", "1.0", "newer"),
        ("plain", "1.0.r1-1", "2", "unknown"),
        ("plain", "1.0.r1.gAbCdEf0-1", "aBcDeF0" + "1" * 57, "current"),
        ("plain", "2025.12.25+abcdef1-2", "a" * 40, "different-commit"),
        ("plain", "abcdef1-2", "a" * 41, "unknown"),
        ("nccl-cuda12", "2.0-1", "v2.0-17", "current"),
        ("plain", "2.0-1", "v2.0-17", "unknown"),
    ],
)
def test_version_policies(name, current, latest, status):
    assert compare(name, current, latest, pyalpm.vercmp) == status


def test_comparator_failure_is_a_warning():
    def broken(_left, _right):
        raise OSError("fixture comparator failure")

    rows = recipe_rows(
        '{"event":"updated","name":"demo","version":"2"}',
        0,
        "demo",
        (("demo", "1-1"),),
        "",
        broken,
    )
    assert rows == (Row("warning", "demo", "unsupported comparison (1-1 -> 2)"),)
    assert report(rows, False, "")[1] == 0
    assert report(rows, True, "")[1] == 1


@settings(max_examples=30, database=None, derandomize=True)
@given(st.integers(1, 50), st.lists(st.integers(51, 100), min_size=1, max_size=10))
def test_first_exact_event_wins_without_collapsing_recipe_rows(first, later):
    lines = [
        {"event": "updated", "name": name, "version": str(version)}
        for name, version in [
            ("base", 90),
            ("split", first),
            *(("split", v) for v in later),
        ]
    ]
    rows = recipe_rows(
        "\n".join(map(json.dumps, lines)),
        0,
        "base",
        (("split", "0-1"), ("split", "0-1"), ("other", "0-1")),
        "",
        pyalpm.vercmp,
    )
    assert rows == (
        Row("outdated", "split", f"0-1 -> {first}"),
        Row("outdated", "split", f"0-1 -> {first}"),
        Row("outdated", "other", "0-1 -> 90"),
    )


@pytest.mark.parametrize("version", ["", "2\0.0", "2.0\n", "2\x1b.0"])
def test_invalid_upstream_version_is_not_repaired(version):
    def unexpected(_left, _right):
        pytest.fail("malformed version reached the comparator")

    rows = recipe_rows(
        json.dumps({"event": "updated", "name": "demo", "version": version}),
        0,
        "demo",
        (("demo", "1-1"),),
        "",
        unexpected,
    )
    assert rows == (Row("warning", "demo", "no unambiguous upstream version returned"),)
    assert report(rows, True, "")[1] == 1


def test_error_text_is_redacted_before_escaping():
    token = "secret\nvalue"
    rows = recipe_rows(
        json.dumps({"level": "error", "event": f"failed {token}\x1b"}),
        7,
        "demo",
        (("demo", "1-1"),),
        token,
        pyalpm.vercmp,
    )
    output, status = report(rows, True, token)
    assert status == 1
    assert "secret" not in output and "value" not in output
    assert "[REDACTED]" in output and "\x1b" not in output
    assert r"\x1b" in output
