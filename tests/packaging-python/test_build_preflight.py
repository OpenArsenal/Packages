# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / ".mise/lib"
sys.path.insert(0, str(LIB))
import chroot
from pkg import build


@pytest.mark.parametrize("invalid", ["duplicate", "missing"])
def test_valid_prefix_cannot_reach_provisioning(tmp_path, monkeypatch, invalid):
    recipe = tmp_path / os.fsdecode(b"recipe-\xff\n")
    recipe.mkdir()
    (recipe / "PKGBUILD").touch()
    second = recipe if invalid == "duplicate" else tmp_path / "gone"
    monkeypatch.setattr(
        build.subprocess, "run", lambda *a, **kw: pytest.fail("provisioned")
    )
    with pytest.raises(ValueError, match="duplicate recipe|PKGBUILD not found"):
        build.execute((str(recipe), str(second)))


def test_repair_stale_repo_stanzas(tmp_path, monkeypatch):
    conf = tmp_path / "root/etc/pacman.conf"
    conf.parent.mkdir(parents=True)
    db = tmp_path / "db"
    db.touch()
    for key, value in {
        "CHROOT_DIR": tmp_path,
        "REPO_NAME": "local",
        "REPO_DIR": tmp_path / "cache",
        "REPO_SIG_LEVEL": "Required TrustedOnly",
        "REPO_DB": db,
    }.items():
        monkeypatch.setenv(key, str(value))
    conf.write_bytes(
        b"[local]\nServer = stale\n[core]\nServer = core\n[local]\nSigLevel = Never\n"
    )
    calls = []

    def install(cmd, mode, perms, source, dest):
        assert (cmd, mode, perms, dest) == ("install", "-m", "0644", conf)
        dest.write_bytes(source.read_bytes())
        calls.append(dest)
        return 0

    monkeypatch.setattr(chroot, "root_command", install)
    assert chroot.enable_repo() == 0
    assert (
        conf.read_text()
        == f"[core]\nServer = core\n\n[local]\nSigLevel = Required TrustedOnly\nServer = file://{tmp_path}/cache\n"
    )
    assert chroot.enable_repo() == 0
    assert calls == [conf]
