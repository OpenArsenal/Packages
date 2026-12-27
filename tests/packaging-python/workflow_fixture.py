# SPDX-License-Identifier: GPL-3.0-or-later
"""Temporary inputs for the portable command-line tests."""

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "tests/fixtures/phase6-maintenance/mock-native"


def stub_build_metadata(commands):
    # These fixtures model the recipe via .SRCINFO and use an empty PKGBUILD.
    makepkg = commands / "makepkg"
    makepkg.write_text(
        '#!/bin/sh\n[ "$1" = --printsrcinfo ] || exit 99\nexec /usr/bin/cat .SRCINFO\n'
    )
    makepkg.chmod(0o755)


class WorkflowTest:
    @pytest.fixture(autouse=True)
    def workspace(self, tmp_path):
        self.work = tmp_path
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.packages = self.work / "source tree"
        self.packages.mkdir()
        self.saved = self.work / "saved selection"
        self.env = {
            "HOME": str(self.work),
            "TMPDIR": str(self.work),
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "LC_ALL": "C",
            "FIXTURE": str(self.work),
            "PACKAGES_DIR": str(self.packages),
            "PACKAGES_FILE": str(self.saved),
            "REPO_NAME": "fixture",
        }

    def stub(self, name, source):
        path = self.bin / name
        # A command may already link to a checked-in fixture.
        path.unlink(missing_ok=True)
        path.write_text("#!/usr/bin/python3 -IB\n" + textwrap.dedent(source))
        path.chmod(0o755)

    def calls(self, command):
        lines = (self.work / "calls").read_text().splitlines()
        return [args for name, args, _ in map(json.loads, lines) if name == command]

    def invoke(self, *args, status=0, cwd=None, **env):
        result = subprocess.run(
            args,
            cwd=cwd or self.work,
            env={**self.env, **env},
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == status, result.stdout + result.stderr
        return result
