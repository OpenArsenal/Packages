# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""File, selection and chroot contracts runnable without an Arch environment."""

import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

LIB = Path(__file__).resolve().parents[2] / ".mise/lib"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(LIB / "pkg"))

import chroot
import clean
import installed_selection
from request_file import read_requested


class TestFileTask:
    @pytest.fixture(autouse=True)
    def workspace(self, tmp_path):
        self.root = tmp_path

    def test_requested_file(self, subtests):
        selection = self.root / "saved selection"
        selection.write_bytes(b"  # comment\r\n  demo  # selected\r\n\nother\n")
        assert read_requested(str(selection)) == ["demo", "other"]
        with (
            patch.object(Path, "read_bytes", side_effect=OSError("read failed")),
            pytest.raises(ValueError, match="unable to read package selection"),
        ):
            read_requested(str(selection))
        selection.write_bytes(b"")
        assert read_requested(str(selection)) == []
        selection.unlink()
        assert read_requested(str(selection)) == []
        dangling = self.root / "dangling"
        dangling.symlink_to(selection)
        for invalid in (self.root, dangling, self.root / "missing-parent/.packages"):
            with (
                subtests.test(invalid=invalid),
                pytest.raises(ValueError, match="invalid package selection file"),
            ):
                read_requested(str(invalid))

    def test_writer_rejects_directory(self):
        with pytest.raises(ValueError, match="invalid package selection destination"):
            installed_selection.write_selected(str(self.root), ["demo"])
        assert list(self.root.iterdir()) == []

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
            assert installed_selection.main() == 1
            generate.assert_called_once_with(["makepkg", "--printsrcinfo"], cwd=demo)
            qualify.assert_not_called()
            assert stdout.getvalue() == ""
        assert saved.read_bytes() == b"# original\n"
        assert saved.stat().st_mode & 0o777 == 0o640
        assert list(self.root.glob("saved selection.*")) == []
        with patch.object(subprocess, "check_output", return_value=b"pkgname = demo\n"):
            assert installed_selection.candidates(recipes) == (
                ["demo"],
                {b"demo": ["demo"]},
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
        assert installed_selection.resolve(directories, index, [b"shared"]) == (
            [],
            [
                "warning: ambiguous installed package 'shared'; skipping source selection"
            ],
        )
        (recipes / "shared/.SRCINFO").write_text("pkgname = shared\n")
        directories, index = installed_selection.candidates(recipes)
        assert installed_selection.resolve(directories, index, [b"shared"]) == (
            ["shared"],
            [],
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
            assert clean.clean(str(self.root), True) == 1
        assert stdout.getvalue() == ""
        assert "unable to enumerate package build logs" in stderr.getvalue()
        assert all(path.is_dir() for path in logs)
        with redirect_stdout(io.StringIO()) as preview:
            assert clean.clean(str(self.root), False) == 0
        assert sorted(preview.getvalue().splitlines()) == sorted(
            [
                *map(str, logs),
                "Preview only. Re-run with --force to remove these log directories.",
            ]
        )
        assert all(path.is_dir() for path in logs)
        with redirect_stdout(io.StringIO()) as applied:
            assert clean.clean(str(self.root), True) == 0
        assert sorted(applied.getvalue().splitlines()) == sorted(map(str, logs))
        assert not any(path.exists() for path in logs)


class TestChroot:
    @pytest.fixture(autouse=True)
    def workspace(self, tmp_path):
        root = tmp_path.resolve()
        self.base = root / "base"
        self.directory = self.base / "build root"
        self.repo = root / "served repo"
        self.db = self.repo / "local.db"
        with (
            patch.dict(
                os.environ,
                CHROOT_BASE=str(self.base),
                CHROOT_DIR=str(self.directory),
                REPO_NAME="local",
                REPO_DIR=str(self.repo),
                REPO_DB=str(self.db),
                REPO_SIG_LEVEL="Required TrustedOnly",
                TMPDIR=str(root),
            ),
            patch.object(chroot, "root_command") as privileged,
        ):
            self.privileged = privileged
            yield

    def test_destroy_requires_a_direct_child_and_disjoint_repository(self, subtests):
        self.directory.mkdir(parents=True)
        (self.base / "escape").symlink_to(self.base.parent)
        (self.base / "alias").symlink_to(self.directory)
        with patch.object(subprocess, "run") as inspect:
            for path in (
                "/",
                ".",
                self.base,
                self.base.parent / "outside",
                self.base / "../outside",
                self.base / "escape/build",
                self.base / "alias",
                self.directory / "nested",
            ):
                with (
                    subtests.test(path=path),
                    pytest.raises(ValueError, match="refusing"),
                ):
                    chroot.destroy(str(path))
            for key, path in (
                ("CHROOT_BASE", "/"),
                ("REPO_DIR", self.base),
                ("REPO_DIR", self.directory),
                ("REPO_DIR", self.directory / "published"),
                ("REPO_DB", self.directory / "published.db"),
            ):
                with (
                    subtests.test(key=key, path=path),
                    patch.dict(os.environ, {key: str(path)}),
                    pytest.raises(ValueError, match="refusing|overlaps"),
                ):
                    chroot.destroy(str(self.directory))
            inspect.assert_not_called()
        self.privileged.assert_not_called()
        assert self.directory.is_dir()

    def test_destroy_checks_mounts_before_requesting_removal(self, subtests):
        self.directory.mkdir(parents=True)
        target = os.fsencode(self.directory).replace(b" ", rb"\x20")
        args = ["findmnt", "--raw", "--noheadings", "--output", "TARGET"]
        with patch.object(subprocess, "run") as inspect:
            for status, output in (
                (47, b"/\n"),
                (0, b""),
                (0, b"/\n" + target + b"\n"),
                (0, b"/\n" + target + b"/mounted\\x20data\n"),
            ):
                inspect.return_value = subprocess.CompletedProcess(args, status, output)
                with (
                    subtests.test(output=output),
                    pytest.raises(ValueError, match="mount"),
                ):
                    chroot.destroy(str(self.directory))
            self.privileged.assert_not_called()
            inspect.return_value = subprocess.CompletedProcess(
                args, 0, b"/\n" + target + b"-other/mount\n"
            )
            self.privileged.return_value = 0
            assert chroot.destroy(str(self.directory)) == 0
            inspect.assert_called_with(args, stdout=subprocess.PIPE, check=False)
        self.privileged.assert_called_once_with(
            "rm", "-rf", "--one-file-system", "--", self.directory
        )

    def test_create_requires_usable_mount_options(self, subtests):
        args = [
            "findmnt",
            "--noheadings",
            "--output",
            "OPTIONS",
            "--target",
            self.base.parent,
        ]
        for status, output in ((47, b"rw\n"), (0, b""), (0, b"rw,nosuid,nodev\n")):
            result = subprocess.CompletedProcess(args, status, output)
            with (
                subtests.test(output=output),
                patch.object(subprocess, "run", return_value=result) as inspect,
                pytest.raises(ValueError, match="mount"),
            ):
                chroot.create(self.directory)
            inspect.assert_called_once_with(args, stdout=subprocess.PIPE, check=False)
        self.privileged.assert_not_called()
        assert not self.base.exists()

    def test_repair_stale_repo_stanzas(self):
        conf = self.directory / "root/etc/pacman.conf"
        conf.parent.mkdir(parents=True)
        self.repo.mkdir()
        self.db.touch()
        options = "[options]\nHoldPkg = pacman\n"
        core = "[core]\nServer = core\n"
        sig = "SigLevel = Required TrustedOnly\n"
        local = f"[local]\n{sig}Server = file://{self.repo}\n"
        expected = options + core + "\n" + local

        def install(cmd, mode, perms, source, dest):
            assert (cmd, mode, perms, dest) == ("install", "-m", "0644", conf)
            dest.write_bytes(source.read_bytes())
            return 0

        self.privileged.side_effect = install
        for original in (
            options + "[local]\nServer = old\n" + core + "[local]\nSigLevel = Never\n",
            options + local + core + "[local]\nServer = stale\nSigLevel = Never\n",
            options + core + local + "Server = file:///wrong/extra\n",
        ):
            conf.write_text(original)
            self.privileged.reset_mock()
            assert chroot.enable_repo() == 0
            assert conf.read_text() == expected
            assert chroot.enable_repo() == 0
            self.privileged.assert_called_once()
