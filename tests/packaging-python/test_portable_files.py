# SPDX-License-Identifier: GPL-3.0-or-later
"""File and selection contracts runnable without an Arch Python environment."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib/pkg"))

import clean
import installed_selection
from request_file import read_requested


class FileTaskTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_requested_file(self):
        selection = self.root / "saved selection"
        selection.write_bytes(b"  # comment\r\n  demo  # selected\r\n\nother\n")
        self.assertEqual(read_requested(str(selection)), ["demo", "other"])
        with (
            patch.object(Path, "read_bytes", side_effect=OSError("read failed")),
            self.assertRaisesRegex(ValueError, "unable to read package selection"),
        ):
            read_requested(str(selection))
        selection.write_bytes(b"")
        self.assertEqual(read_requested(str(selection)), [])
        selection.unlink()
        self.assertEqual(read_requested(str(selection)), [])
        dangling = self.root / "dangling"
        dangling.symlink_to(selection)
        for invalid in (self.root, dangling, self.root / "missing-parent/.packages"):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(ValueError, "invalid package selection file"),
            ):
                read_requested(str(invalid))

    def test_writer_rejects_directory(self):
        with self.assertRaisesRegex(
            ValueError, "invalid package selection destination"
        ):
            installed_selection.write_selected(str(self.root), ["demo"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_partial_recipe_metadata_preserves_selection(self):
        recipes = self.root / "source tree"
        demo = recipes / "demo"
        demo.mkdir(parents=True)
        (demo / "PKGBUILD").touch()
        saved = self.root / "saved selection"
        saved.write_bytes(b"# original\n")
        saved.chmod(0o640)
        versions = {b"demo": b"1-1"}
        env = {
            "PACKAGES_DIR": str(recipes),
            "PACKAGES_FILE": str(saved),
            "REPO_NAME": "fixture",
            "usage_dry_run": "false",
        }
        error = subprocess.CalledProcessError(
            49, ["makepkg", "--printsrcinfo"], output=b"pkgname = demo\n"
        )
        with (
            patch.dict(os.environ, env),
            patch.object(
                installed_selection, "inventories", return_value=(versions, versions)
            ),
            patch.object(subprocess, "check_output", side_effect=error) as generate,
            patch.object(installed_selection, "qualifying") as qualify,
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(installed_selection.main(), 1)
            generate.assert_called_once_with(["makepkg", "--printsrcinfo"], cwd=demo)
            qualify.assert_not_called()
            self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(saved.read_bytes(), b"# original\n")
        self.assertEqual(saved.stat().st_mode & 0o777, 0o640)
        self.assertEqual(list(self.root.glob("saved selection.*")), [])
        with patch.object(subprocess, "check_output", return_value=b"pkgname = demo\n"):
            self.assertEqual(
                installed_selection.candidates(recipes),
                (["demo"], {b"demo": ["demo"]}),
            )

    def test_ambiguous_outputs_use_actual_providers(self):
        recipes = self.root / "source tree"
        for name, output in (
            ("shared-alt", "shared"),
            ("shared-extra", "shared"),
            ("shared", "unrelated"),
        ):
            directory = recipes / name
            directory.mkdir(parents=True)
            (directory / "PKGBUILD").touch()
            (directory / ".SRCINFO").write_text(f"pkgname = {output}\n")
        directories, index = installed_selection.candidates(recipes)
        self.assertEqual(
            installed_selection.resolve(directories, index, [b"shared"]),
            (
                [],
                [
                    "warning: ambiguous installed package 'shared'; skipping source selection"
                ],
            ),
        )
        (recipes / "shared/.SRCINFO").write_text("pkgname = shared\n")
        directories, index = installed_selection.candidates(recipes)
        self.assertEqual(
            installed_selection.resolve(directories, index, [b"shared"]),
            (["shared"], []),
        )

    def test_clean_refuses_partial_scan(self):
        logs = [self.root / name / "logs" for name in ("demo", "with spaces")]
        for path in logs:
            path.mkdir(parents=True)
        original = os.scandir
        calls = 0

        def interrupted(fd):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise PermissionError(13, "Permission denied", str(self.root))
            return original(fd)

        with (
            patch.object(os, "scandir", side_effect=interrupted),
            redirect_stdout(io.StringIO()) as stdout,
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(clean.clean(str(self.root), True), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("unable to enumerate package build logs", stderr.getvalue())
        self.assertTrue(all(path.is_dir() for path in logs))
        with redirect_stdout(io.StringIO()) as preview:
            self.assertEqual(clean.clean(str(self.root), False), 0)
        self.assertCountEqual(
            preview.getvalue().splitlines(),
            [
                *map(str, logs),
                "Preview only. Re-run with --force to remove these log directories.",
            ],
        )
        self.assertTrue(all(path.is_dir() for path in logs))
        with redirect_stdout(io.StringIO()) as applied:
            self.assertEqual(clean.clean(str(self.root), True), 0)
        self.assertCountEqual(applied.getvalue().splitlines(), list(map(str, logs)))
        self.assertFalse(any(path.exists() for path in logs))
