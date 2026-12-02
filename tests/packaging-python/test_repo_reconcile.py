# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import reconcile
from test_repo_records import ONE, archive


@pytest.mark.parametrize(
    "failure", ["partial-makepkg", "malformed-db", "partial-scan", "empty"]
)
def test_partial_inspection_preserves_database(tmp_path, monkeypatch, failure):
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    db = tmp_path / "repo.db"
    records = [("removed/desc", ONE)]
    if failure == "malformed-db":
        records.append(("broken/desc", b"%NAME%\nincomplete\n"))
    archive(db, records)
    original = db.read_bytes()
    for name in ("first", "second"):
        recipe = recipes / name
        if failure == "empty":
            continue
        recipe.mkdir()
        (recipe / "PKGBUILD").touch()
        (recipe / ".SRCINFO").write_text(f"pkgname = {name}\n")
    if failure == "partial-makepkg":
        (recipes / "second/.SRCINFO").unlink()
        native = tmp_path / "makepkg"
        native.write_text("#!/bin/sh\necho 'pkgname = plausible'\nexit 42\n")
        native.chmod(0o755)
    if failure == "partial-scan":

        def scan(self):
            yield recipes / "first"
            raise OSError("directory read failed")

        monkeypatch.setattr(Path, "iterdir", scan)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin")
    monkeypatch.setenv("PACKAGES_DIR", str(recipes))
    monkeypatch.setenv("REPO_DB", str(db))
    monkeypatch.setenv("REPO_NAME", "custom")
    monkeypatch.setattr(
        reconcile,
        "native_write",
        lambda *args: pytest.fail("partial scan reached repo-remove"),
    )
    assert reconcile.main() == 1
    assert db.read_bytes() == original
