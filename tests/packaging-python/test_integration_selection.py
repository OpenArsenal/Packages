# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise select-installed with partial, invalid and overlapping package data."""

from pathlib import Path

import pytest
from workflow_fixture import ROOT, WorkflowTest

TASK = ROOT / ".mise/tasks/pkg/select-installed"
MOCK = Path(__file__).with_name("installed-mock-command")
ORIGINAL = b"existing-package\n# keep this comment\n"


class TestSelection(WorkflowTest):
    @pytest.fixture(autouse=True)
    def inputs(self, workspace):
        self.saved.write_bytes(ORIGINAL)
        self.saved.chmod(0o640)
        (self.bin / "pacman-conf").symlink_to(MOCK)
        (self.work / "pacman").symlink_to(MOCK)
        self.stub(
            "pacman",
            """
            import os
            import sys
            from pathlib import Path

            if sys.argv[1] == os.environ.get("FAIL_QUERY"):
                sys.stdout.write(os.environ["REPLY"])
                sys.stderr.write(os.environ["WARNING"])
                sys.exit(int(os.environ["STATUS"]))
            os.execv(Path(os.environ["FIXTURE"]) / "pacman", sys.argv)
            """,
        )
        self.installed("demo")
        self.recipe("demo", "demo")

    def installed(self, *names):
        rows = "".join(f"{name} 1-1\n" for name in names)
        (self.work / "installed").write_text(rows)
        (self.work / "sync").write_text("".join(f"fixture {n} 1-1\n" for n in names))
        for name in names:
            local = self.work / "fixture db/local" / f"{name}-1-1"
            local.mkdir(parents=True, exist_ok=True)
            (local / "desc").write_text(
                f"%NAME%\n{name}\n\n%VERSION%\n1-1\n\n%PACKAGER%\nFixture Packager\n\n"
            )

    def recipe(self, name, *outputs):
        directory = self.packages / name
        directory.mkdir()
        (directory / "PKGBUILD").touch()
        (directory / ".SRCINFO").write_text(
            f"pkgbase = {name}\n" + "".join(f"pkgname = {n}\n" for n in outputs)
        )

    def assert_preserved(self):
        assert self.saved.read_bytes() == ORIGINAL
        assert self.saved.stat().st_mode & 0o777 == 0o640
        assert list(self.work.glob("saved selection.*")) == []

    def test_failed_queries_preserve_selection(self, subtests):
        local = "Name : demo\nVersion : 1-1\n"
        remote = "Repository : fixture\n" + local
        for query, reply, status, warning in (
            ("-Q", "", 37, ""),
            ("-Q", "demo 1-1\n", 37, ""),
            ("-Qi", local + "Packager : partial\n", 48, ""),
            ("-Qi", local + "\n", 0, ""),
            ("-Qi", local + "Packager : Fixture Packager\n\n", 0, "read failed"),
            ("-Qi", local + "Packager : None\n\n", 0, ""),
            ("-Sl", "fixture demo 1-1\n", 37, ""),
            ("-Sl", "fixture demo\n", 0, ""),
            ("-Sl", "fixture demo 1-1\nfixture demo 2-1\n", 0, ""),
            ("-Si", remote + "\n", 0, ""),
            ("-Si", remote + "Packager : partial\n", 48, ""),
        ):
            for preview in ("false", "true"):
                with subtests.test(query=query, reply=reply, preview=preview):
                    result = self.invoke(
                        TASK,
                        status=1,
                        usage_dry_run=preview,
                        FAIL_QUERY=query,
                        REPLY=reply,
                        STATUS=str(status),
                        WARNING=warning,
                    )
                    assert result.stdout == ""
                    if query == "-Q":
                        assert "unable to list installed" in result.stderr
                    elif query == "-Sl":
                        assert "repository" in result.stderr
                    else:
                        assert "package metadata" in result.stderr
                        assert "demo" in result.stderr
                    self.assert_preserved()

    def test_invalid_source_directory(self, subtests):
        file = self.work / "file"
        file.touch()
        for path in (self.work / "missing", file):
            with subtests.test(path=path):
                result = self.invoke(TASK, status=1, PACKAGES_DIR=str(path))
                assert str(path) in result.stderr
                self.assert_preserved()

    def preview(self, expected):
        result = self.invoke(TASK, usage_dry_run="true")
        assert (result.stdout, result.stderr) == (expected + "\n", "")
        self.assert_preserved()

    def test_absent_and_matching_sync_entries(self):
        sync = self.work / "sync"
        sync.write_text("fixture other 1-1\n")
        self.preview("")
        sync.write_text("fixture demo 1-1 [installed]\n")
        self.preview("demo")
        self.invoke(TASK)
        assert self.saved.read_bytes() == b"demo\n"

    def test_overlapping_providers_under_spaced_root(self):
        self.recipe("alternate", "exclusive", "shared")
        self.recipe("shared", "shared")
        self.installed("exclusive", "shared")
        self.preview("alternate")
        self.installed("shared")
        self.preview("shared")
        self.installed("exclusive", "shared")
        result = self.invoke(TASK)
        assert result.stdout == f"Wrote 1 package(s) to {self.saved}\n"
        assert self.saved.read_bytes() == b"alternate\n"
