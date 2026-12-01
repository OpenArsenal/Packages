# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ORACLE = ROOT / "tests/fixtures/phase5a-installed/.mise/tasks"


def invoke(script, **env):
    result = subprocess.run(
        [script], check=False, env={**os.environ, **env}, capture_output=True
    )
    return result.returncode, result.stdout, result.stderr


@pytest.mark.parametrize("missing", ["", "REPO_NAME", "REPO_DIR", "REPO_SIG_LEVEL"])
def test_config_contract(missing):
    env = {
        "REPO_NAME": "test",
        "REPO_DIR": "/some path",
        "REPO_SIG_LEVEL": "Required TrustedOnly",
    }
    if missing:
        env[missing] = ""
    expected = (
        (1, b"", f"error: {missing} not set\n".encode())
        if missing
        else (
            0,
            b"[test]\nSigLevel = Required TrustedOnly\nServer = file:///some path\n",
            b"",
        )
    )
    for scripts in (ORACLE, ROOT / ".mise/tasks"):
        assert invoke(scripts / "repo/config", **env) == expected


def test_clean_contract(tmp_path):
    for scripts in (ORACLE, ROOT / ".mise/tasks"):
        base = tmp_path / "pkg"
        base.mkdir(exist_ok=True)
        env = {"PACKAGES_DIR": str(base)}
        logs = base / ".hidden/logs"
        logs.mkdir(parents=True)
        line = os.fsencode(logs) + b"\n"
        assert invoke(scripts / "pkg/clean", **env) == (
            0,
            line
            + b"Preview only. Re-run with --force to remove these log directories.\n",
            b"",
        )
        assert logs.is_dir()
        assert invoke(scripts / "pkg/clean", **env, usage_force="true") == (
            0,
            line,
            b"",
        )
        assert invoke(scripts / "pkg/clean", **env) == (
            0,
            b"No package build logs found.\n",
            b"",
        )
        logs.parent.rmdir()


def test_clean_refuses_parent_swap(tmp_path, monkeypatch, capsys):

    monkeypatch.syspath_prepend(str(ROOT / ".mise/lib/pkg"))
    import clean

    package = tmp_path / "packages/demo"
    (package / "logs").mkdir(parents=True)
    outside = tmp_path / "other"
    (outside / "logs").mkdir(parents=True)
    scan = clean.discover

    def swap(root, path):
        targets = scan(root, path)
        package.rename(tmp_path / "moved")
        package.symlink_to(outside)
        return targets

    monkeypatch.setattr(clean, "discover", swap)
    assert clean.clean(str(package.parent), True) == 1
    assert (outside / "logs").is_dir() and (tmp_path / "moved/logs").is_dir()
    assert "unable to remove" in capsys.readouterr().err


def test_clean_refuses_partial_scan(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(ROOT / ".mise/lib/pkg"))
    import clean

    for name in ("a", "b"):
        (tmp_path / name / "logs").mkdir(parents=True)
    original = os.scandir
    calls = 0

    def interrupted(fd):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise PermissionError(13, "Permission denied", str(tmp_path))
        return original(fd)

    monkeypatch.setenv("usage_force", "true")
    monkeypatch.setenv("PACKAGES_DIR", str(tmp_path))
    monkeypatch.setattr(os, "scandir", interrupted)
    assert clean.main() == 1
    assert capsys.readouterr().out == ""
    assert all((tmp_path / name / "logs").is_dir() for name in ("a", "b"))


def test_native_cleaner_failure_paths(tmp_path):
    statuses = []
    for scripts in (ORACLE, ROOT / ".mise/tasks"):
        packages = tmp_path / "packages"
        env = {"PACKAGES_DIR": str(packages), "LC_ALL": "C", "usage_force": "true"}
        missing = invoke(scripts / "pkg/clean", **env)
        logs = packages / "package with spaces/logs"
        logs.mkdir(parents=True)
        entry = logs / "entry"
        entry.touch()
        try:
            logs.parent.chmod(0o400)
            discovery = invoke(scripts / "pkg/clean", **env)
            logs.parent.chmod(0o700)
            logs.chmod(0o500)
            deletion = invoke(scripts / "pkg/clean", **env)
            assert entry.exists()
        finally:
            logs.parent.chmod(0o700)
            logs.chmod(0o700)
        entry.unlink()
        logs.rmdir()
        logs.parent.rmdir()
        packages.rmdir()
        statuses.append((missing, discovery, deletion))
    assert statuses[0] == statuses[1]
    assert all(result[0] == 1 for result in statuses[1])


def test_clean_checks_unrelated_directories_before_removing_logs(tmp_path):
    logs = tmp_path / "valid/logs"
    logs.mkdir(parents=True)
    denied = tmp_path / "other"
    (denied / "nonlog").mkdir(parents=True)
    (denied / "also-unrelated").mkdir()
    try:
        denied.chmod(0o400)
        outputs = [
            invoke(
                root / "pkg/clean",
                PACKAGES_DIR=str(tmp_path),
                LC_ALL="C",
                usage_force="true",
            )
            for root in (ORACLE, ROOT / ".mise/tasks")
        ]
    finally:
        denied.chmod(0o700)
    assert outputs[0] == outputs[1]
    assert outputs[0][:2] == (1, b"") and logs.is_dir()
