# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the toolkit codec worker and two-file publication with a synthetic recipe."""

import io
import os
import runpy
import sys
from contextlib import redirect_stderr
from unittest.mock import patch

import pytest
from workflow_fixture import NATIVE, ROOT, WorkflowTest

REF = "ab" * 20
LATEST = "8.1.2_156.0.8078.99"
CURRENT = "8.1.1_156.0.8078.91"


class TestCodec(WorkflowTest):
    def prepare(self):
        # The worker selects the composite version format by directory name.
        name = "chromium-ffmpeg"
        directory = self.packages / name
        directory.mkdir()
        self.build = directory / "PKGBUILD"
        self.info = directory / ".SRCINFO"
        (directory / ".nvchecker.toml").write_text(f"[{name}]\n")
        version = "${_ffmpeg_pkgver}_${_chromium_version}"
        self.build.write_text(
            f"pkgname={name}\n"
            "_ffmpeg_pkgver=8.1.1\n_chromium_version=156.0.8078.91\n"
            f"pkgver={version}\n"
            "pkgrel=3\n"
            "# Chromium 156.0.8078.91 third_party/ffmpeg submodule commit.\n"
            "_chromium_ffmpeg_ref=0000000000000000000000000000000000000000\n"
            'source=("sigs.base64::https://example.invalid/${_chromium_ffmpeg_ref}")\n'
            "sha256sums=('old')\n"
        )
        self.env.update(CASE="ok", TARGET=LATEST)
        for tool in ("vercmp", "git", "curl"):
            (self.bin / tool).symlink_to(NATIVE)
        self.stub(
            "nvchecker",
            """
            import json
            import os
            import sys
            import tomllib
            from pathlib import Path

            assert sys.argv[1] == "--file"
            config = tomllib.loads(Path(sys.argv[2]).read_text())
            if os.environ["CASE"] == "query":
                sys.exit(42)
            name = Path.cwd().name
            assert name in config
            print(json.dumps({"event": "updated", "name": name, "version": os.environ["TARGET"]}))
            """,
        )
        self.stub(
            "updpkgsums",
            """
            import os
            import sys
            from pathlib import Path

            assert Path(os.environ["SRCDEST"]).is_dir()
            recipe = Path("PKGBUILD")
            recipe.write_text(recipe.read_text().replace("'old'", "'refreshed'"))
            if os.environ["CASE"] == "checksum":
                sys.exit(43)
            """,
        )
        # Evaluate the version expression in the synthetic PKGBUILD only.
        makepkg = self.bin / "makepkg"
        makepkg.write_text("""#!/usr/bin/bash
set -eu
[[ "$1" == --printsrcinfo ]]
source ./PKGBUILD
[[ "$CASE" != metadata ]] || exit 44
if [[ "$CASE" == wrong ]]; then pkgver=0; fi
echo "pkgbase = $pkgname
pkgver = $pkgver
pkgrel = $pkgrel
source = ${source[0]}
sha256sums = ${sha256sums[0]}
pkgname = $pkgname"
""")
        makepkg.chmod(0o755)
        result = self.invoke("makepkg", "--printsrcinfo", cwd=directory)
        self.info.write_text(result.stdout)

    def pair(self):
        return self.build.read_bytes(), self.info.read_bytes()

    def latest(self, **options):
        return self.invoke(
            "/usr/bin/python3",
            "-IB",
            ROOT / ".mise/lib/pkg/codec.py",
            self.build.parent,
            "--latest",
            **options,
        )

    def test_latest_updates_pair(self):
        self.prepare()
        self.latest()
        lines = self.build.read_text().splitlines()
        assert "_ffmpeg_pkgver=8.1.2" in lines
        assert "_chromium_version=156.0.8078.99" in lines
        assert f"_chromium_ffmpeg_ref={REF}" in lines
        (curl,) = self.calls("curl")
        assert curl[-1].endswith("/156.0.8078.99/DEPS?format=TEXT")
        assert f"pkgver = {LATEST}" in self.info.read_text()
        assert "sha256sums = refreshed" in self.info.read_text()

    def test_failed_updates_preserve_both_files(self, subtests):
        self.prepare()
        original = self.pair()
        for case, error in (
            ("query", "nvchecker failed (exit 42)"),
            ("checksum", "exit status 43"),
            ("metadata", "exit status 44"),
            ("wrong", "generated .SRCINFO does not match"),
        ):
            with subtests.test(case=case):
                result = self.latest(status=1, CASE=case)
                assert error in result.stderr
                assert self.pair() == original
        self.stub("curl", 'print("503", end="")')
        result = self.latest(status=1)
        assert "could not fetch Chromium DEPS" in result.stderr
        assert self.pair() == original

    def test_reject_unreviewed_version_changes(self, subtests):
        self.prepare()
        original = self.pair()
        for version, error in (
            ("8.1.2_155.0.8000.1", "refusing to downgrade"),
            ("9.0_156.0.8078.99", "FFmpeg major changed"),
            ("8.2.0_156.0.8078.99", "FFmpeg maintenance series changed"),
        ):
            with subtests.test(version=version):
                result = self.latest(status=1, TARGET=version)
                assert error in result.stderr
                assert self.pair() == original

    def test_repair_pin_once(self):
        self.prepare()
        self.latest(TARGET=CURRENT)
        assert "pkgrel=4" in self.build.read_text().splitlines()
        assert "pkgrel = 4" in self.info.read_text()
        repaired = self.pair()
        assert "already synchronized" in self.latest(TARGET=CURRENT).stdout
        assert self.pair() == repaired

    def test_second_rename_failure_and_interruption(self, subtests):
        with patch.object(sys, "path", sys.path.copy()):
            codec = runpy.run_path(str(ROOT / ".mise/lib/pkg/codec.py"))
        candidate = self.work / "candidate"
        candidate.write_bytes(b"new build")
        original = [b"old build", b"old info"]
        replace = os.replace
        for case, error in (
            ("rollback", OSError),
            ("restore-fails", ValueError),
            ("interrupt", KeyboardInterrupt),
        ):
            with subtests.test(case=case):
                directory = self.work / case
                directory.mkdir()
                self.build = directory / "PKGBUILD"
                self.info = directory / ".SRCINFO"
                self.build.write_bytes(original[0])
                self.info.write_bytes(original[1])

                def inject(source, target, case=case):
                    if target == self.info:
                        if case == "interrupt":
                            replace(source, target)
                            raise KeyboardInterrupt
                        raise OSError("second rename failed")
                    if case == "restore-fails" and target.read_bytes() != original[0]:
                        raise OSError("rollback failed")
                    replace(source, target)

                with (
                    patch.object(os, "replace", inject),
                    redirect_stderr(io.StringIO()) as log,
                    pytest.raises(error) as exc,
                ):
                    codec["install_pair"](directory, candidate, "new info", original)
                if case == "rollback":
                    assert self.pair() == tuple(original)
                    assert list(directory.glob(".*.codec-*")) == []
                    continue
                expected = b"new info" if case == "interrupt" else original[1]
                assert self.pair() == (b"new build", expected)
                report = log.getvalue() if case == "interrupt" else str(exc.value)
                for name, data in zip(("PKGBUILD", ".SRCINFO"), original, strict=True):
                    (backup,) = directory.glob(f".{name}.codec-*")
                    assert backup.read_bytes() == data
                    assert str(backup) in report
