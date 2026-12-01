# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent Bash behavior and candidate replay on isolated consumer inputs."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ORACLE = ROOT / "tests/fixtures/installed-bash"


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    # Absolute paths through a checkout and selection containing spaces.
    root = tmp_path / "consumer checkout"
    sources, bin_dir = root / "recipes", root / "bin"
    sources.mkdir(parents=True)
    bin_dir.mkdir()
    for tool in ("pacman", "nvchecker", "timeout", "vercmp", "jq"):
        (bin_dir / tool).symlink_to(ORACLE / "mock-command")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("FIXTURE", str(root))
    monkeypatch.setenv("PKGBUILDS_ROOT", str(root))
    monkeypatch.setenv("PACKAGES_DIR", str(sources))
    monkeypatch.setenv("PACKAGES_FILE", str(root / "saved selection"))
    monkeypatch.setenv("REPO_NAME", "fixture")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return root


def recipe(root, directory, base, outputs, lines=None, *, status=0, config=None):
    path = root / "recipes" / directory
    path.mkdir()
    (path / "PKGBUILD").touch()
    (path / ".SRCINFO").write_text(
        f"pkgbase = {base}\n" + "".join(f"\tpkgname = {name}\n" for name in outputs)
    )
    if lines is not None:
        (path / ".nvchecker.toml").write_text(
            config if config is not None else f'[{base}]\nsource = "fixture"\n'
        )
        (path / "log").write_text("\n".join(lines) + "\n")
        (path / "status").write_text(str(status))
    return path


def event(name, version):
    return json.dumps({"event": "updated", "name": name, "version": version})


def run(task, root, checkout=ORACLE, **env):
    (root / "trace").unlink(missing_ok=True)
    proc = subprocess.run(
        ["bash", checkout / ".mise/tasks" / task],
        cwd=root,
        env={**os.environ, **env},
        capture_output=True,
        check=False,
        timeout=15,
    )
    trace = root / "trace"
    calls = (
        [json.loads(line) for line in trace.read_text().splitlines()]
        if trace.exists()
        else []
    )
    return (proc.returncode, proc.stdout, proc.stderr), calls


def checker_fixture(root):
    split = recipe(
        root,
        "a split",
        "base",
        ("alpha", "beta", "beta", "missing"),
        [
            "invalid json",
            "true",
            '["updated"]',
            event("beta", 3),
            event("beta", "9"),
            event("base", "v2.0"),
            event("other", "99"),
        ],
        config='[__config__]\nnewver = "do-not-write"\n[base]\nsource = "fixture"\n',
    )
    recipe(root, "b", "git", ("git",), [event("other", "F" * 40)])
    recipe(root, "c", "nccl", ("nccl-cuda12",), [event("nccl", "v2.0-17")])
    recipe(root, "d", "skip", ("skip",))
    recipe(
        root,
        "e",
        "bad",
        ("bad",),
        [
            '{"level":"error","event":"z token-secret"}',
            '{"level":"error","event":"a"}',
            '{"level":"error","event":"a"}',
        ],
        status=7,
    )
    recipe(root, "f", "timeout", ("timeout",), ["rate limit"], status=137)
    untouched = recipe(
        root,
        "g",
        "state",
        ("state",),
        [event("state", "2")],
        config='[__config__]\n"newver" = "do-not-write"\n[state]\nsource = "fixture"\n',
    )
    (root / "installed").write_text(
        "alpha 3:1.0-1\nbeta 1-1\ngit 1.r8.gabcdef1-2\nnccl-cuda12 2.0-1\n"
        "skip 1-1\nbad 1-1\ntimeout 1-1\nstate 1-1\nforeign 5-1\n"
    )
    return split, untouched


REPORT = b"""Checked 9 installed local package(s).

Outdated (1):
  alpha: 3:1.0-1 -> v2.0

Different-commit (1):
  git: 1.r8.gabcdef1-2 -> FFFFFFFFFFFF

Current: 1

Skipped (1):
  skip: no nvchecker config

Warnings (5):
  beta: no unambiguous upstream version returned
  beta: no unambiguous upstream version returned
  bad: a; z [REDACTED]
  timeout: upstream timed out after 30s
  state: unable to make nvchecker config read-only
"""


@pytest.mark.parametrize("strict", ["false", "true"])
def test_checker_bash_contract(consumer, strict):
    split, untouched = checker_fixture(consumer)
    result, calls = run(
        "check-installed", consumer, usage_strict=strict, GITHUB_TOKEN="token-secret"
    )
    assert result == (int(strict == "true"), REPORT, b"")
    assert calls[0] == ["pacman", ["-Q"], str(consumer)]
    timeouts = [(args, cwd) for tool, args, cwd in calls if tool == "timeout"]
    assert [Path(cwd).name for _, cwd in timeouts] == ["a split", "b", "c", "e", "f"]
    assert all(
        args[:3] == ["--kill-after=1s", "30s", "nvchecker"] for args, _ in timeouts
    )
    assert "newver" in (split / ".nvchecker.toml").read_text()
    assert "newver" in (untouched / ".nvchecker.toml").read_text()
    assert not list(consumer.rglob("do-not-write"))


@pytest.mark.parametrize(
    "case", ["preview", "apply", "empty", "empty-apply", "invalid", "partial", "race"]
)
def test_selection_bash_contract(consumer, case):
    recipe(consumer, "a split", "base", ("shared", "unique"))
    recipe(consumer, "shared", "shared", ("shared",))
    recipe(consumer, "z unrelated", "fake", ("fake",))
    (consumer / "installed").write_text("shared 1-1\nunique 1-1\n")
    sync = {
        "empty": "fixture other 1-1\n",
        "empty-apply": "fixture other 1-1\n",
        "invalid": "fixture shared\n",
    }
    (consumer / "sync").write_text(
        sync.get(case, "fixture shared 8-1\nfixture unique 9-1\n")
    )
    saved = consumer / "saved selection"
    saved.write_bytes(b"# original\n")
    saved.chmod(0o640)
    result, calls = run(
        "pkg/select-installed",
        consumer,
        usage_dry_run="true" if case in ("preview", "empty") else "false",
        SYNC_STATUS="37" if case == "partial" else "0",
        FAIL_INFO="fixture/unique" if case == "race" else "",
    )
    assert calls[0] == ["pacman", ["-Sl", "--", "fixture"], str(consumer)]
    match case:
        case "apply" | "empty-apply":
            count = int(case == "apply")
            assert result == (0, f"Wrote {count} package(s) to {saved}\n".encode(), b"")
            assert saved.read_bytes() == (b"a split\n" if count else b"")
            assert saved.stat().st_mode & 0o777 == 0o600
            return
        case "preview":
            assert result == (0, b"a split\n", b"")
        case "empty":
            assert result == (0, b"\n", b"")
        case "invalid":
            assert result == (
                1,
                b"",
                b"error: invalid pacman repository listing: fixture\n",
            )
        case "partial":
            assert result == (
                1,
                b"",
                (
                    b"error: pacman repository unavailable: fixture\n"
                    b"       configure and refresh the repository before selecting installed packages\n"
                ),
            )
        case "race":
            assert result == (
                1,
                b"",
                b"error: unable to read repository package metadata: fixture/unique\n",
            )
    assert saved.read_bytes() == b"# original\n"
    assert saved.stat().st_mode & 0o777 == 0o640
