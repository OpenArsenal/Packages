# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise both public codec wrappers and the two-file publication boundary."""

import io
import os
import runpy
import shutil
import sys
from contextlib import redirect_stderr
from unittest.mock import patch

from workflow_fixture import NATIVE, ROOT, WorkflowTest

REF = "ab" * 20
LATEST = "8.1.2_156.0.8078.99_8.3"
CURRENT = "8.1.1_156.0.8078.91"


class CodecTests(WorkflowTest):
    def prepare(self, name="vivaldi-ffmpeg"):
        (self.work / ".mise").symlink_to(ROOT / ".mise")
        directory = self.packages / name
        directory.mkdir()
        self.wrapper = directory / "update-ffmpeg-ref.sh"
        self.build = directory / "PKGBUILD"
        self.info = directory / ".SRCINFO"
        for filename in (self.wrapper.name, ".nvchecker.toml"):
            shutil.copyfile(ROOT / "packages" / name / filename, directory / filename)
        version = "${_ffmpeg_pkgver}_${_chromium_version}"
        if name == "vivaldi-ffmpeg":
            version += "_${_vivaldi_major_version}"
        self.build.write_text(
            f"pkgname={name}\n"
            "_ffmpeg_pkgver=8.1.1\n_chromium_version=156.0.8078.91\n"
            "_vivaldi_major_version=8.0\n"
            f"pkgver={version}\n"
            "pkgrel=3\n"
            "# Chromium 156.0.8078.91 third_party/ffmpeg submodule commit.\n"
            "_chromium_ffmpeg_ref=0000000000000000000000000000000000000000\n"
            'source=("sigs.base64::https://example.invalid/${_chromium_ffmpeg_ref}")\n'
            "sha256sums=('old')\n"
        )
        self.env.update(CASE="ok", TARGET=LATEST, SERIES="8.3")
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
            versions = {name: os.environ["TARGET"]}
            if name == "vivaldi-ffmpeg":
                versions[name + ":vivaldi"] = "8.3"
                versions[name + ":codec-series"] = os.environ["SERIES"]
            for key, version in versions.items():
                assert key in config
                print(json.dumps({"event": "updated", "name": key, "version": version}))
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
        return self.invoke("bash", self.wrapper, "--latest", **options)

    def test_vivaldi_latest(self):
        self.prepare()
        self.latest()
        lines = self.build.read_text().splitlines()
        self.assertIn("_ffmpeg_pkgver=8.1.2", lines)
        self.assertIn("_chromium_version=156.0.8078.99", lines)
        self.assertIn("_vivaldi_major_version=8.3", lines)
        self.assertIn(f"_chromium_ffmpeg_ref={REF}", lines)
        (curl,) = self.calls("curl")
        self.assertTrue(curl[-1].endswith("/156.0.8078.99/DEPS?format=TEXT"))
        self.assertIn(f"pkgver = {LATEST}", self.info.read_text())
        self.assertIn("sha256sums = refreshed", self.info.read_text())

    def test_failed_updates_preserve_both_files(self):
        self.prepare()
        original = self.pair()
        for case, error in (
            ("query", "nvchecker failed (exit 42)"),
            ("checksum", "exit status 43"),
            ("metadata", "exit status 44"),
            ("wrong", "generated .SRCINFO does not match"),
        ):
            with self.subTest(case=case):
                result = self.latest(status=1, CASE=case)
                self.assertIn(error, result.stderr)
                self.assertEqual(self.pair(), original)
        self.stub("curl", 'print("503", end="")')
        result = self.latest(status=1)
        self.assertIn("could not fetch Chromium DEPS", result.stderr)
        self.assertEqual(self.pair(), original)

    def test_reject_unreviewed_version_changes(self):
        self.prepare()
        original = self.pair()
        for version, error in (
            ("8.1.2_155.0.8000.1_8.3", "refusing to downgrade"),
            ("9.0_156.0.8078.99_8.3", "FFmpeg major changed"),
            ("8.2.0_156.0.8078.99_8.3", "FFmpeg maintenance series changed"),
        ):
            with self.subTest(version=version):
                result = self.latest(status=1, TARGET=version)
                self.assertIn(error, result.stderr)
                self.assertEqual(self.pair(), original)

    def test_repair_pin_once(self):
        self.prepare("chromium-ffmpeg")
        self.latest(TARGET=CURRENT)
        self.assertIn("pkgrel=4", self.build.read_text().splitlines())
        self.assertIn("pkgrel = 4", self.info.read_text())
        repaired = self.pair()
        self.assertIn("already synchronized", self.latest(TARGET=CURRENT).stdout)
        self.assertEqual(self.pair(), repaired)

    def test_vivaldi_series_must_match(self):
        self.prepare()
        target = CURRENT + "_8.3"
        original = self.pair()
        result = self.latest(status=1, TARGET=target, SERIES="8.2")
        self.assertIn("are not synchronized", result.stderr)
        self.assertEqual(self.pair(), original)
        self.latest(TARGET=target)
        self.assertIn("_vivaldi_major_version=8.3", self.build.read_text().splitlines())
        self.assertIn("pkgrel=1", self.build.read_text().splitlines())
        self.assertIn(f"pkgver = {target}", self.info.read_text())

    def test_second_rename_failure_and_interruption(self):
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
            with self.subTest(case=case):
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
                    self.assertRaises(error) as exc,
                ):
                    codec["install_pair"](directory, candidate, "new info", original)
                if case == "rollback":
                    self.assertEqual(self.pair(), tuple(original))
                    self.assertEqual(list(directory.glob(".*.codec-*")), [])
                    continue
                expected = b"new info" if case == "interrupt" else original[1]
                self.assertEqual(self.pair(), (b"new build", expected))
                report = log.getvalue() if case == "interrupt" else str(exc.exception)
                for name, data in zip(("PKGBUILD", ".SRCINFO"), original, strict=True):
                    (backup,) = directory.glob(f".{name}.codec-*")
                    self.assertEqual(backup.read_bytes(), data)
                    self.assertIn(str(backup), report)
