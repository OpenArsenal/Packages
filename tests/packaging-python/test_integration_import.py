# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the public AUR importer with disposable clones and destinations."""

import json
import shutil

from workflow_fixture import NATIVE, ROOT, WorkflowTest

IMPORT = ROOT / ".mise/tasks/aur/import"
AUR = "https://aur.archlinux.org/demo.git"
ARCH = "https://gitlab.archlinux.org/archlinux/packaging/packages/demo.git"
ORIGINAL = b"original recipe\n"


class ImportTests(WorkflowTest):
    def setUp(self):
        super().setUp()
        (self.bin / "git").symlink_to(NATIVE)
        self.recipe = self.packages / "demo/PKGBUILD"
        self.recipe.parent.mkdir()
        self.recipe.write_bytes(ORIGINAL)
        self.env.update(
            usage_packages="'demo'",
            usage_source="auto",
            usage_force="true",
            CASE="auto",
        )

    def urls(self):
        return [args[-2] for args in self.calls("git") if args[0] == "clone"]

    def test_refusal_before_clone(self):
        for env, error in (
            ({"usage_packages": '"unterminated'}, "unable to decode"),
            ({"usage_force": "false"}, "already exists"),
        ):
            with self.subTest(env=env):
                result = self.invoke(IMPORT, status=1, **env)
                self.assertIn(error, result.stderr)
                self.assertFalse((self.work / "calls").exists())
                self.assertEqual(self.recipe.read_bytes(), ORIGINAL)

    def test_partial_or_missing_recipe(self):
        self.stub(
            "git",
            """
            import os
            import sys
            from pathlib import Path

            assert sys.argv[1:5] == ["clone", "--depth", "1", "--"]
            stage = Path(sys.argv[-1])
            stage.mkdir(exist_ok=True)
            if os.environ["CASE"] == "partial":
                (stage / "PKGBUILD").write_text("partial")
                sys.exit(47)
            (stage / "README").touch()
            """,
        )
        for case in ("partial", "no-recipe"):
            with self.subTest(case=case):
                result = self.invoke(IMPORT, status=1, CASE=case)
                self.assertIn("Could not import a regular PKGBUILD", result.stderr)
                self.assertEqual(self.recipe.read_bytes(), ORIGINAL)
                self.assertEqual(list(self.packages.glob(".import*")), [])

    def test_failed_install_and_restore(self):
        self.stub(
            "mv",
            """
            import os
            import sys
            from pathlib import Path

            if sys.argv[1] == "-nT":
                installing = Path(sys.argv[-2]).name.startswith(".import.")
                if installing or os.environ["CASE"] == "restore-fails":
                    sys.exit(48)
            os.execv("/usr/bin/mv", sys.argv)
            """,
        )
        result = self.invoke(IMPORT, status=1, CASE="install-fails")
        self.assertIn("unable to install", result.stderr)
        self.assertEqual(self.recipe.read_bytes(), ORIGINAL)
        self.assertEqual(list(self.packages.glob(".import*")), [])

        result = self.invoke(IMPORT, status=1, CASE="restore-fails")
        (backup,) = self.packages.glob(".import-backup.*/original")
        self.assertEqual((backup / "PKGBUILD").read_bytes(), ORIGINAL)
        self.assertIn(str(backup), result.stderr)
        self.assertFalse(self.recipe.exists())
        self.assertEqual(list(self.packages.glob(".import.*")), [])

    def test_fallback_discards_partial_clone(self):
        self.invoke(IMPORT)
        self.assertEqual(self.urls(), [AUR, ARCH])
        self.assertEqual(self.recipe.read_bytes(), b'touch "$FIXTURE/executed"\n')
        self.assertEqual(list(self.recipe.parent.iterdir()), [self.recipe])
        self.assertFalse((self.work / "executed").exists())
        self.assertEqual(list(self.packages.glob(".import*")), [])

    def test_mise_preserves_quoted_url_and_second_package(self):
        (self.work / "mise.toml").write_text(
            f"[task_config]\nincludes = [{json.dumps(str(ROOT / '.mise/tasks'))}]\n"
            '[vars]\npackaging_state_lock = "import-test"\n'
        )
        mise = shutil.which("mise")
        self.assertIsNotNone(mise, "mise is required to verify task argument parsing")
        url = "https://example.invalid/it's-a-fixture/quoted.git"
        self.env = {k: v for k, v in self.env.items() if not k.startswith("usage_")}
        self.invoke(
            mise,
            "run",
            "--skip-tools",
            "aur:import",
            "--source",
            "aur",
            "--",
            url,
            "second",
            CASE="import",
            MISE_OFFLINE="true",
            MISE_STATE_DIR=str(self.work / "state"),
            MISE_TRUSTED_CONFIG_PATHS=str(self.work),
        )
        self.assertEqual(self.urls(), [url, "https://aur.archlinux.org/second.git"])
        for name in ("quoted", "second"):
            self.assertTrue((self.packages / name / "PKGBUILD").is_file())
