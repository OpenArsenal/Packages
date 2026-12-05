# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_planner_cli import archive, fixture
from test_repository_trust import configure_keyring, gpg, make_signer, stop, trust

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/pkg"))
from native_probe import InspectionError, check_archive, inspect_target, local_database


@pytest.mark.parametrize(
    ("metadata", "valid"),
    [
        (b"%NAME%\ndemo\n\n%URL%\n\n%VERSION%\n1-1\n", True),
        (b"%NAME%\ndemo\n\n%VERSION%\n1-1\n\n%URL%\n", True),
        (b"%NAME%\n\n%VERSION%\n1-1\n\n%URL%\n", False),
        (b"%NAME%\ndemo\n\n%VERSION%\n\n%URL%\n", False),
        (b"%NAME%\ndemo\n\n%VERSION%\n1-1\n\n%URL%\n\n%URL%\n", False),
    ],
)
def test_empty_local_url(tmp_path, metadata, valid):
    directory = tmp_path / "local" / "demo-1-1"
    directory.mkdir(parents=True)
    (directory.parent / "ALPM_DB_VERSION").write_bytes(b"9\n")
    (directory / "desc").write_bytes(metadata)
    (directory / "files").touch()
    if valid:
        local_database(tmp_path)
    else:
        with pytest.raises(InspectionError):
            local_database(tmp_path)


@pytest.mark.parametrize(
    ("extra", "valid"),
    [
        (b"%FILENAME%\nntfsplus-udev.pkg.tar.zst\n", True),
        (b"%FILENAME%\n", False),
        (b"%FILENAME%\n../outside\n", False),
        (b"%FILENAME%\nntfsplus-udev.pkg.tar.zst\n\n%URL%\n", False),
    ],
)
def test_empty_sync_url(tmp_path, extra, valid):
    db = tmp_path / "openarsenal.db"
    metadata = b"%NAME%\nntfsplus-udev\n\n%VERSION%\n1:1.0.0-1\n\n%URL%\n\n" + extra
    archive(db, **{"ntfsplus-udev-1:1.0.0-1": metadata})
    if valid:
        check_archive(db)
    else:
        with pytest.raises(InspectionError):
            check_archive(db)


def contents(root):
    return {
        path.relative_to(root): (
            path.lstat().st_mode,
            os.readlink(path)
            if path.is_symlink()
            else path.read_bytes()
            if path.is_file()
            else None,
        )
        for path in root.rglob("*")
    }


def configured(tmp_path, level="Never"):
    sync, config = fixture(tmp_path, f"SigLevel = {level}")
    local = sync.parent / "local"
    for package in local.iterdir():
        if package.is_dir():
            (package / "files").touch()
    wrapper = tmp_path / "included.conf"
    wrapper.write_text(f"[options]\nInclude = {config}\n")
    return sync, local, wrapper


@pytest.mark.parametrize(
    "case",
    [
        "hit",
        "miss",
        "empty",
        "absent",
        "version",
        "partial",
        "files",
        "unreadable",
        "bad-sync",
        "partial-sync",
        "notice-symlink",
        "notice-directory",
    ],
)
def test_lookup(tmp_path, case):
    sync, local, config = configured(tmp_path)
    desc = local / "installed-only-1-1/desc"
    notice = local / "CACHY_UPDATE_NOTICE"
    if case == "notice-symlink":
        notice.symlink_to(local / "ALPM_DB_VERSION")
    elif case == "notice-directory":
        notice.mkdir()
    else:
        notice.write_bytes(b"fixture-notice-id\n")
    if case in {"empty", "absent"}:
        shutil.rmtree(local)
        if case == "empty":
            local.mkdir()
    elif case == "version":
        (local / "ALPM_DB_VERSION").write_bytes(b"not a version")
    elif case == "partial":
        desc.write_bytes(b"%NAME%\ninstalled-only\n")
    elif case == "files":
        (desc.parent / "files").unlink()
    elif case == "bad-sync":
        (sync / "stable.db").write_bytes(b"partial download")
    elif case == "partial-sync":
        archive(sync / "stable.db", **{"uncounted-1-1": b"%NAME%\nuncounted\n\n"})
    before = contents(tmp_path)
    if case == "unreadable":
        desc.chmod(0)
    try:
        if case in {"hit", "miss"}:
            target = "missing=1" if case == "miss" else "first-provider=1-1"
            assert inspect_target(target, config) == (case == "hit")
        else:
            with pytest.raises(InspectionError):
                inspect_target("missing=1", config)
    finally:
        if case == "unreadable":
            assert stat.S_IMODE(desc.stat().st_mode) == 0
            desc.chmod(stat.S_IMODE(before[desc.relative_to(tmp_path)][0]))
    assert contents(tmp_path) == before


def test_successful_native_process_cannot_write_database(tmp_path, monkeypatch):
    _, local, config = configured(tmp_path)
    mock = tmp_path / "pacman"
    mock.write_text("""#!/usr/bin/python3 -IB
import errno,os,sys
from pathlib import Path
db=Path(sys.argv[sys.argv.index('--dbpath')+1])/'local'
marker=db/'ALPM_DB_VERSION'
for attempt in [lambda: marker.write_text('changed'),lambda: (db/'new').touch(),lambda:marker.chmod(0),lambda:os.utime(marker,(100,100)),lambda:marker.unlink()]:
    try: attempt()
    except OSError as err:
        assert err.errno == errno.EROFS, err
    else: sys.exit(12)
print('first-provider')
""")
    mock.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin")
    before = contents(tmp_path)
    stamp = (local / "ALPM_DB_VERSION").stat().st_mtime_ns
    assert inspect_target("first-provider=1-1", config)
    assert contents(tmp_path) == before
    assert (local / "ALPM_DB_VERSION").stat().st_mtime_ns == stamp


@pytest.mark.parametrize("keyboxd", [False, True])
def test_signed_cold_and_warm(tmp_path, keyboxd):
    sync, _, conf = configured(tmp_path, "PackageNever DatabaseRequired")
    ring = tmp_path / "keyring"
    configure_keyring(ring, keyboxd)
    home = tmp_path / "signer"
    fingerprint = make_signer(home, "probe")
    try:
        trust(ring, gpg(home, "--export"), fingerprint)
        for db in sync.glob("*.db"):
            gpg(home, "--detach-sign", str(db))
        stop(ring)
        for warm in [False, True]:
            if warm:
                subprocess.run(
                    [
                        "/usr/bin/pacman",
                        "--config",
                        conf,
                        "-Spdd",
                        "--print-format",
                        "%n",
                        "first-provider=1-1",
                    ],
                    check=True,
                    capture_output=True,
                )
            before = contents(tmp_path)
            assert inspect_target("first-provider=1-1", conf)
            assert not inspect_target("missing=1", conf)
            assert contents(tmp_path) == before
        (sync / "other.db.sig").write_bytes(b"invalid signature")
        before = contents(tmp_path)
        with pytest.raises(InspectionError):
            inspect_target("missing=1", conf)
        assert contents(tmp_path) == before
    finally:
        stop(ring)
        stop(home)


@pytest.mark.parametrize(
    ("target", "expected"),
    [("real=1", False), ("stable/absent=1", False), ("info/browse=1", True)],
)
def test_native_target_selection(tmp_path, target, expected):
    _, _, conf = configured(tmp_path)
    before = contents(tmp_path)
    assert inspect_target(target, conf) is expected
    assert contents(tmp_path) == before


def test_inspection_error_stops_multi_recipe_apply(tmp_path):
    import json

    from test_maintenance_contract import prepare

    args, env = prepare(tmp_path, "recipe", "defer", ROOT)
    (tmp_path / "database/local/ALPM_DB_VERSION").unlink()
    packages = tmp_path / "packages"
    shutil.copytree(packages / "demo", packages / "second")
    env["usage_package"] = "demo second"
    before = contents(packages)
    result = subprocess.run(
        args, check=False, env=env, cwd=tmp_path, capture_output=True
    )
    assert result.returncode == 1
    assert b"ALPM_DB_VERSION" in result.stderr and b"Deferred" not in result.stderr
    calls = [
        json.loads(line)[0] for line in (tmp_path / "calls").read_text().splitlines()
    ]
    assert calls.count("pkgctl") == calls.count("makepkg") == 1
    assert "pacman" not in calls
    assert contents(packages) == before
