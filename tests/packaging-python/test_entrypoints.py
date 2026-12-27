# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5A contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the toolkit entrypoints before environment provisioning."""

import ast
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def invoke(path, *args, env=None, cwd=None):
    return subprocess.run(
        [path, *args], env=env, cwd=cwd, capture_output=True, check=False, timeout=30
    )


def test_system_python_syntax():
    # These files run under the host interpreter before uv provisioning.
    mise = ROOT / ".mise"
    scripts = sorted(
        p for p in (mise / "tasks").rglob("*") if p.is_file() and not p.suffix
    )
    modules = (
        "packaging_env",
        "chroot",
        "pkg/build_task",
        "pkg/request_file",
        "pkg/clean",
        "pkg/installed_selection",
        "pkg/codec",
        "pkg/staging",
        "repo/config",
        "repo/host",
        "aur/import_recipe",
    )
    for path in [*scripts, *(mise / "lib" / f"{name}.py" for name in modules)]:
        ast.parse(path.read_bytes(), filename=str(path), feature_version=(3, 11))


def test_mise_tasks_without_recipes(tmp_path):
    project = tmp_path / "toolkit"
    config = project / ".mise"
    shutil.copytree(ROOT / ".mise/tasks", config / "tasks")
    shutil.copy2(ROOT / ".mise/config.toml", config)
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "MISE_OFFLINE": "true",
        "MISE_TRUSTED_CONFIG_PATHS": str(project),
    }
    result = invoke("mise", "tasks", "validate", cwd=project, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (project / "packages").exists()


class TestEntrypoint:
    @pytest.fixture(autouse=True)
    def workspace(self, tmp_path):
        self.directory = tmp_path
        self.toolkit = self.directory / "toolkit"
        for name in (
            ".mise/lib/packaging_env.py",
            ".mise/tasks/doctor",
            ".mise/tasks/py/sync",
        ):
            target = self.toolkit / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        self.env = {"PATH": str(self.bin), "HOME": str(self.directory)}

    def task(self, name, **env):
        return invoke(
            self.toolkit / ".mise/tasks" / name,
            env={**self.env, **env},
            cwd=self.directory,
        )

    def test_doctor_reports_missing_tools(self):
        result = self.task("doctor")
        assert result.returncode == 1
        assert b"Missing: makepkg\n" in result.stdout
        assert b"Missing: timeout\n" in result.stdout
        assert b"OK\n" not in result.stdout
        assert result.stderr == b""

    def test_doctor_requires_timeout_not_jq(self):
        for name in (
            "arch-nspawn",
            "bash",
            "bsdtar",
            "curl",
            "findmnt",
            "git",
            "gpg",
            "makechrootpkg",
            "makepkg",
            "mkarchroot",
            "nvchecker",
            "paccache",
            "pacman",
            "pacman-conf",
            "pkgctl",
            "python3",
            "repo-add",
            "repo-remove",
            "sudo",
            "updpkgsums",
            "vercmp",
        ):
            (self.bin / name).symlink_to("/bin/true")
        result = self.task("doctor")
        assert (result.returncode, result.stdout, result.stderr) == (
            1,
            b"Missing: timeout\n",
            b"",
        )
        (self.bin / "timeout").symlink_to("/bin/true")
        result = self.task("doctor")
        assert (result.returncode, result.stdout, result.stderr) == (0, b"OK\n", b"")

    def test_doctor_does_not_use_consumer_environment(self):
        active = self.directory / "active"
        active.mkdir()
        (active / "packaging_env.py").write_text('raise RuntimeError("wrong module")\n')
        for name in ("uv", "mise", "python", "python3"):
            executable = self.bin / name
            executable.write_text(
                '#!/bin/sh\nprintf called > "$VIRTUAL_ENV/called"\nexit 95\n'
            )
            executable.chmod(0o700)
        result = self.task(
            "doctor",
            usage_python="true",
            VIRTUAL_ENV=str(active),
            PYTHONPATH=str(active),
            UV_PROJECT_ENVIRONMENT=str(active),
        )
        assert result.returncode == 1
        assert b"missing .venv" in result.stderr
        assert not (self.toolkit / ".venv").exists()
        assert not (active / "called").exists()

    def test_sync_preserves_unprovisioned_environment(self):
        venv = self.toolkit / ".venv"
        venv.mkdir()
        sentinel = venv / "untouched"
        sentinel.write_bytes(b"old environment")
        result = self.task("py/sync")
        assert result.returncode == 1
        assert result.stdout == b""
        assert b"incomplete provisioning" in result.stderr
        assert sentinel.read_bytes() == b"old environment"
        assert list(venv.iterdir()) == [sentinel]
        assert not (self.toolkit / ".venv.setup").exists()
        assert not list(self.toolkit.glob(".venv-backup.*"))
