# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import prune_capture as capture

KEEP = "demo-1-1-any.pkg.tar.zst"
OLD = "demo-0-1-any.pkg.tar.zst"
ORPHAN = "orphan-1-1-any.pkg.tar.zst"


@pytest.mark.parametrize("race", ["replace", "disappear", "collision", "root"])
def test_concurrent_capture_keeps_competing_bytes(tmp_path, monkeypatch, capsys, race):
    repo = tmp_path / "real repo"
    repo.mkdir()
    alias = tmp_path / "repo"
    alias.symlink_to(repo)
    for name in (KEEP, OLD, OLD + ".sig", ORPHAN):
        (repo / name).write_text(name)
    plans = [(ORPHAN, "unindexed", [ORPHAN]), (OLD, "old", [OLD, OLD + ".sig"])]
    ready = threading.Barrier(2, timeout=10)
    done = threading.Barrier(2, timeout=10)
    rename = os.rename

    # Stop the actual rename after the final stat and before name lookup.
    def paused(src, dst, **kwargs):
        if src == OLD:
            ready.wait()
            done.wait()
        return rename(src, dst, **kwargs)

    monkeypatch.setattr(capture.os, "rename", paused)

    def writer():
        ready.wait()
        if race == "disappear":
            os.replace(repo / OLD, tmp_path / "moved")
        elif race == "root":
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / OLD).write_text("outside")
            alias = tmp_path / "alias"
            alias.symlink_to(outside)
            os.replace(alias, tmp_path / "repo")
        else:
            (tmp_path / "new").write_text("competing")
            os.replace(tmp_path / "new", repo / OLD)
            if race == "collision":
                (repo / ORPHAN).write_text("new orphan")
        done.wait()

    worker = threading.Thread(target=writer)
    worker.start()
    fd = os.open(alias, os.O_DIRECTORY)

    def check():
        if not os.path.samestat(os.fstat(fd), alias.stat()):
            raise ValueError("root changed")

    try:
        inspected = {n: capture.stamp(capture.entry(fd, n)) for n in os.listdir(fd)}
        with pytest.raises((ValueError, OSError)):
            capture.remove_archives(fd, alias, plans, inspected, check, quiet=True)
    finally:
        os.close(fd)
    worker.join(10)
    assert not worker.is_alive()
    assert (repo / KEEP).read_text() == KEEP
    if race != "root":
        assert (repo / (OLD + ".sig")).exists()
    messages = capsys.readouterr().err
    if race in ("replace", "collision"):
        (recovery,) = repo.glob(".prune-*/" + OLD)
        assert str(recovery) in messages and recovery.read_text() == "competing"
    if race == "collision":
        (recovery,) = repo.glob(".prune-*/" + ORPHAN)
        assert str(recovery) in messages and recovery.read_text() == ORPHAN
        assert (repo / ORPHAN).read_text() == "new orphan"
    elif race == "root":
        assert (tmp_path / "outside" / OLD).read_text() == "outside"
        for name in (OLD, OLD + ".sig", ORPHAN):
            (recovery,) = repo.glob(".prune-*/" + name)
            assert recovery.read_text() == name and str(recovery) in messages
    else:
        assert (repo / ORPHAN).read_text() == ORPHAN


def test_replacement_after_first_deletion_retains_remaining_capture(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in (ORPHAN, OLD, OLD + ".sig"):
        (repo / name).write_text(name)
    deleted = threading.Barrier(2, timeout=10)
    replaced = threading.Barrier(2, timeout=10)
    unlink = os.unlink

    def intercept(name, **kwargs):
        unlink(name, **kwargs)
        if name == ORPHAN:
            deleted.wait()
            replaced.wait()

    def compete():
        deleted.wait()
        (repo / (OLD + ".sig")).write_text("competing")
        replaced.wait()

    monkeypatch.setattr(capture.os, "unlink", intercept)
    worker = threading.Thread(target=compete)
    fd = os.open(repo, os.O_DIRECTORY)
    fstat = os.fstat

    # Two directory changes can share a timestamp. Keep the writer and unlink real.
    def same_tick(handle):
        info = fstat(handle)
        if handle == fd:
            return SimpleNamespace(
                st_dev=info.st_dev, st_ino=info.st_ino, st_ctime_ns=1
            )
        return info

    monkeypatch.setattr(capture.os, "fstat", same_tick)
    try:
        inspected = {n: capture.stamp(capture.entry(fd, n)) for n in os.listdir(fd)}
        worker.start()
        with pytest.raises(ValueError, match="repository changed"):
            capture.remove_archives(
                fd,
                repo,
                [(ORPHAN, "unindexed", [ORPHAN]), (OLD, "old", [OLD, OLD + ".sig"])],
                inspected,
                lambda: None,
                quiet=True,
            )
        worker.join(10)
    finally:
        os.close(fd)
    assert not (repo / ORPHAN).exists()
    assert (repo / OLD).read_text() == OLD
    assert (repo / (OLD + ".sig")).read_text() == "competing"
    (saved,) = repo.glob(".prune-*/" + OLD + ".sig")
    assert saved.read_text() == OLD + ".sig" and str(saved) in capsys.readouterr().err
