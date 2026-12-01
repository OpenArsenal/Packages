# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import io
import os
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
from records import Package, read_packages


def archive(path, members, mode="w"):
    with tarfile.open(path, mode) as stream:
        for name, data in members:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            stream.addfile(member, io.BytesIO(data))


ONE = b"%NAME%\none\n\n%VERSION%\n1\n\n%PROVIDES%\nplain\nvirtual=2\n"


@pytest.mark.parametrize("mode", ["w", "w:bz2", "w:xz", "w:gz", "w:zst"])
def test_member_identity_and_provides(tmp_path, mode):
    db = tmp_path / "custom.db"
    assert read_packages(db) == ()
    archive(db, [("a/desc", ONE), ("b/desc", ONE.replace(b"\n1\n", b"\n2\n"))], mode)
    assert read_packages(db) == tuple(
        Package("one", v, None, ("plain", "virtual=2")) for v in ("1", "2")
    )


@pytest.mark.parametrize(
    "members",
    [
        [("a/desc", ONE + ONE), ("b/desc", b"%DESC%\nincomplete\n")],
        [("a/desc", ONE), ("a/desc", ONE)],
        [("a/desc", ONE), ("b/files", b"")],
    ],
)
def test_reject_bad_member(tmp_path, members):
    db = tmp_path / "custom.db"
    archive(db, members)
    with pytest.raises(ValueError, match="incomplete"):
        read_packages(db)


def test_reject_failed_producer_after_complete_archive(tmp_path, monkeypatch):
    db = tmp_path / "db"
    archive(db, [("a/desc", ONE)])
    mock = tmp_path / "bsdtar"
    mock.write_text('#!/bin/sh\ncat "$DB"\nexit 42\n')
    mock.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DB", str(db))
    with pytest.raises(ValueError, match="unable to inspect"):
        read_packages(db)
