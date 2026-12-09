# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import signal
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib/pkg"))
from installed_selection import qualifying, resolve, write_selected


def test_shared_outputs_byte_order():
    dirs = ["affine", "affine-git"]
    index = {key: dirs for key in (b"affine", b"affine-git", b"unmatched")}
    index[b"aaa"] = ["alt", "other"]
    assert resolve(dirs, index, list(reversed(index))) == (
        ["affine"],
        ["warning: ambiguous installed package 'aaa'; skipping source selection"],
    )
    index[b"unique"] = ["affine-git"]
    assert resolve(dirs, index, list(index)) == (
        ["affine-git"],
        ["warning: ambiguous installed package 'aaa'; skipping source selection"],
    )


def test_first_bad_descriptor_is_byte_ordered(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "installed_selection.query", lambda *a, **kw: os.fsencode(tmp_path)
    )
    with pytest.raises(ValueError, match="descriptor: a$"):
        qualifying({b"z", b"a"}, {b"z": b"1", b"a": b"1"}, {}, "test")


@pytest.mark.parametrize("interrupted", [False, True])
def test_replace_failure(tmp_path, monkeypatch, interrupted):
    saved = tmp_path / "saved"
    saved.write_bytes(b"prior")
    saved.chmod(0o640)

    def fail(src, dst):
        if interrupted:
            raise SystemExit(128 + signal.SIGTERM)
        raise OSError("rename failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(SystemExit if interrupted else OSError):
        write_selected(str(saved), ["replacement"])
    assert saved.read_bytes() == b"prior" and saved.stat().st_mode & 0o777 == 0o640
    assert list(tmp_path.iterdir()) == [saved]


def test_replace_symlink_entry(tmp_path):
    original = tmp_path / "target"
    original.write_bytes(b"target")
    link = tmp_path / "link"
    link.symlink_to(original)
    write_selected(str(link), ["p"])
    assert not link.is_symlink() and link.read_bytes() == b"p\n"
    assert original.read_bytes() == b"target"
