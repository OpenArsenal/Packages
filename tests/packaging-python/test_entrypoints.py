# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5A contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bootstrap contracts that need only Python's standard library."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def invoke(path, *args, env=None, cwd=None):
    return subprocess.run(
        [path, *args], env=env, cwd=cwd, capture_output=True, check=False, timeout=30
    )


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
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
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Missing: makepkg\n", result.stdout)
        self.assertIn(b"Missing: timeout\n", result.stdout)
        self.assertNotIn(b"OK\n", result.stdout)
        self.assertEqual(result.stderr, b"")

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
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (1, b"Missing: timeout\n", b""),
        )
        (self.bin / "timeout").symlink_to("/bin/true")
        result = self.task("doctor")
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr), (0, b"OK\n", b"")
        )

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
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"missing .venv", result.stderr)
        self.assertFalse((self.toolkit / ".venv").exists())
        self.assertFalse((active / "called").exists())

    def test_sync_preserves_unprovisioned_environment(self):
        venv = self.toolkit / ".venv"
        venv.mkdir()
        sentinel = venv / "untouched"
        sentinel.write_bytes(b"old environment")
        result = self.task("py/sync")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"incomplete provisioning", result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"old environment")
        self.assertEqual(list(venv.iterdir()), [sentinel])
        self.assertFalse((self.toolkit / ".venv.setup").exists())
        self.assertFalse(list(self.toolkit.glob(".venv-backup.*")))
