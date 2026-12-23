# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the public source and metadata verifiers on a disposable recipe."""

import hashlib
import sys

from workflow_fixture import ROOT, WorkflowTest


class SourceTests(WorkflowTest):
    def test_srcinfo_consistency(self):
        script = ROOT / "tests/check-srcinfo.sh"
        recipe = self.packages / "PKGBUILD"
        info = self.packages / ".SRCINFO"
        recipe.write_text("pkgname=sample\npkgver=1\npkgrel=1\n")
        info.write_text(
            "pkgbase = sample\n\tpkgver = 1\n\tpkgrel = 1\n\npkgname = sample\n"
        )
        self.stub(
            "makepkg",
            r"""
            import os
            import sys
            from pathlib import Path

            assert sys.argv[1:] == ["--printsrcinfo"]
            lines = Path("PKGBUILD").read_text().splitlines()
            fields = dict(line.split("=") for line in lines)
            print("pkgbase = sample")
            if os.environ.get("PARTIAL"):
                sys.exit(17)
            print(f"\tpkgver = {fields['pkgver']}\n\tpkgrel = 1\n\npkgname = sample")
            sys.exit(int(os.environ.get("MAKEPKG_STATUS", "0")))
            """,
        )
        args = ["bash", script, self.packages]
        self.invoke(*args)
        for env in ({"PARTIAL": "1"}, {"MAKEPKG_STATUS": "17"}):
            result = self.invoke(*args, status=1, **env)
            self.assertIn("cannot generate .SRCINFO", result.stderr)
        recipe.write_text("pkgname=sample\npkgver=2\npkgrel=1\n")
        self.assertIn("stale .SRCINFO", self.invoke(*args, status=1).stderr)
        info.unlink()
        self.assertIn("missing .SRCINFO", self.invoke(*args, status=1).stderr)

    def test_checksum_and_install_hook(self):
        script = ROOT / "tests/check-local-source-checksums.py"
        source = self.packages / "script.sh"
        hook = self.packages / "demo.install"
        source.write_bytes(b"original file\n")
        hook.write_text("post_install() { :; }\n")
        digest = hashlib.sha512(source.read_bytes()).hexdigest()
        (self.packages / ".SRCINFO").write_text(
            "pkgbase = demo\n\tinstall = demo.install\n\tsource = script.sh\n"
            f"\tsha512sums = {digest}\n"
        )
        args = [sys.executable, "-IB", script, self.packages]
        self.assertIn("Verified 1 local source", self.invoke(*args).stdout)
        source.write_bytes(b"changed file\n")
        result = self.invoke(*args, status=1)
        self.assertIn("sha512sums mismatch for script.sh", result.stderr)
        source.write_bytes(b"original file\n")
        hook.unlink()
        result = self.invoke(*args, status=1)
        self.assertIn("missing install script: demo.install", result.stderr)
