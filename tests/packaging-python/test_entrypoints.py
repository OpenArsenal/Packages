# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5A contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "tests/fixtures/python-entrypoints-bash"


def invoke(path, *args, env=None, cwd=None):
    return subprocess.run(
        [path, *args], env=env, cwd=cwd, capture_output=True, check=False, timeout=30
    )


def test_frozen_doctor_reports_missing_tools(tmp_path):
    result = invoke("/bin/bash", REFERENCE / ".mise/tasks/doctor", env={"PATH": ""})
    # With no dirname the reference cannot resolve its bootstrap.
    assert result.returncode != 0 and b"dirname" in result.stderr

    (tmp_path / "dirname").symlink_to("/usr/bin/dirname")
    result = invoke(
        "/bin/bash", REFERENCE / ".mise/tasks/doctor", env={"PATH": str(tmp_path)}
    )
    assert result.returncode == 1
    assert b"Missing: jq\n" in result.stdout and b"Missing: timeout\n" in result.stdout
    assert b"OK\n" not in result.stdout


def test_frozen_sync_refuses_an_existing_environment(tmp_path):
    import shutil

    toolkit = tmp_path / "toolkit"
    shutil.copytree(REFERENCE, toolkit)
    (toolkit / ".venv").mkdir()
    sentinel = toolkit / ".venv/untouched"
    sentinel.write_bytes(b"old environment")
    result = invoke(
        "/bin/bash", toolkit / ".mise/tasks/py/sync", env={**os.environ}, cwd=tmp_path
    )
    assert result.returncode == 1 and not result.stdout
    assert result.stderr == (
        b"Move the existing toolkit .venv aside before provisioning a fresh environment.\n"
    )
    assert sentinel.read_bytes() == b"old environment"
    assert not (toolkit / ".venv.setup").exists()
