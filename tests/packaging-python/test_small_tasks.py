# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ORACLE = ROOT / "tests/fixtures/phase5a-installed/.mise/tasks"


def invoke(script, **env):
    result = subprocess.run([script], env={**os.environ, **env}, capture_output=True)
    return result.returncode, result.stdout, result.stderr


@pytest.mark.parametrize("missing", ["", "REPO_NAME", "REPO_DIR", "REPO_SIG_LEVEL"])
def test_config_contract(missing):
    env = dict(
        REPO_NAME="test", REPO_DIR="/some path", REPO_SIG_LEVEL="Required TrustedOnly"
    )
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
        env = dict(PACKAGES_DIR=str(base))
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
