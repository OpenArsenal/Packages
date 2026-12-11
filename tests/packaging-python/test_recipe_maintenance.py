# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import fcntl
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_environment import toolkit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/pkg"))
import update


@given(st.binary(min_size=20, max_size=20))
def test_git_identity_is_prefix_not_version(remote):
    commit = remote.hex()
    row = {
        "pkgbase": "demo",
        "status": "warning",
        "local_version": f"r12.g{commit[:9].upper()}",
        "upstream_version": commit,
    }
    update.normalize(row, {"demo"})
    assert row["status"] == "success" and not row["out_of_date"]


@pytest.mark.parametrize(
    "failure", ["first", "second", "rollback", "interrupt", "raced"]
)
def test_release_publication(tmp_path, monkeypatch, failure, capsys):
    build, info = tmp_path / "PKGBUILD", tmp_path / ".SRCINFO"
    build.write_bytes(b"old")
    build.chmod(0o751)
    info.write_bytes(b"oldinfo")
    info.chmod(0o640)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / build.name).write_bytes(b"new")
    (stage / info.name).write_bytes(b"newinfo")
    rename = os.replace
    n = 0

    def replace(src, dst):
        nonlocal n
        n += 1
        if failure == "first" and n == 1:
            raise OSError("injected first")
        if failure == "raced" and n == 2:
            build.write_bytes(b"concurrent")
        if n == 2 and failure != "interrupt" or n == 3 and failure == "rollback":
            raise OSError("injected failure")
        rename(src, dst)
        if failure == "interrupt" and n == 2:
            raise SystemExit(143)

    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises((OSError, SystemExit)):
        update.publish(tmp_path, stage, (b"old", b"oldinfo"), 0o751)
    backups = list(tmp_path.glob(".PKGBUILD.backup.*"))
    if failure == "second":
        assert not backups and build.read_bytes() == b"old"
    else:
        assert len(backups) == 1
        assert backups[0].read_bytes() == b"old"
        assert backups[0].stat().st_mode & 0o777 == 0o751
        assert str(backups[0]) in capsys.readouterr().err
    if failure == "raced":
        assert build.read_bytes() == b"concurrent"
    if failure == "interrupt":
        assert info.read_bytes() == b"newinfo" and info.stat().st_mode & 0o777 == 0o644
    else:
        assert info.read_bytes() == b"oldinfo" and info.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("invalid", [False, None, 7, "0"])
def test_comparison_failure_is_not_a_miss(invalid):
    with pytest.raises(ValueError, match="invalid vercmp"):
        update.version_order("1", "2", lambda a, b: invalid)


def test_environment_lease_before_native_input(request, tmp_path):
    checkout = request.getfixturevalue(toolkit.__name__)
    fd = os.open(checkout, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            [checkout / ".mise/tasks/pkg/update"],
            env={**os.environ, "PACKAGES_DIR": str(tmp_path)},
            cwd=tmp_path,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 1 and b"Python environment busy" in result.stderr
    finally:
        os.close(fd)


def test_public_update_missing_environment(request, tmp_path):
    checkout = request.getfixturevalue(toolkit.__name__)
    result = subprocess.run(
        [checkout / ".mise/tasks/pkg/update"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and b"missing .venv" in result.stderr


def test_archive_versions_and_aliases(tmp_path):
    directories = []
    for i, (name, version, provide) in enumerate(
        [("one", "1:2-3", "alias=3"), ("one", "1:1-1", "alias=2")]
    ):
        parent = tmp_path / str(i)
        parent.mkdir()
        directories.append(str(i))
        (parent / "desc").write_text(
            f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%PROVIDES%\n{provide}\nplain\n"
        )
    db = tmp_path / "repo.db"
    subprocess.run(["bsdtar", "-cf", db, "-C", tmp_path, *directories], check=True)
    assert update.published_versions(str(db)) == {"one": ["1:2-3"], "alias": ["3", "2"]}
    db.write_bytes(b"broken archive")
    with pytest.raises(ValueError, match="unable to inspect"):
        update.published_versions(str(db))


OUTDATED = "  ! demo: upgrade from version 1 to 2\n"


@pytest.mark.parametrize(
    ("case", "status", "stderr"),
    [
        ("empty", 0, OUTDATED),
        ("missing", 0, OUTDATED),
        ("broken", 1, "error: invalid package selection file: <fixture>/requests\n"),
        ("comments", 0, OUTDATED),
        (
            "selected-none",
            0,
            (
                "Skipping selected package not found in repository: missing\n"
                "No nvchecker-enabled packages are selected in <fixture>/requests.\n"
            ),
        ),
        ("explicit-missing", 1, "error: package not found: missing\n"),
        (
            "symlink",
            1,
            "error: package directory escapes PACKAGES_DIR: <fixture>/packages/bad\n",
        ),
        ("invalid-words", 1, "error: unable to decode task arguments\n"),
        ("space", 0, OUTDATED),
        ("json", 2, OUTDATED),
        ("apply-json", 2, "error: --json cannot be combined with --apply\n"),
        ("no-sums", 2, "error: --no-update-checksums requires --apply\n"),
        ("apply-list", 2, "error: --list-outdated cannot be combined with --apply\n"),
        ("git-malformed", 1, "error: version check: "),
        ("manual", 0, OUTDATED),
    ],
)
def test_recipe_cli_contract(tmp_path, case, status, stderr):
    from test_maintenance_contract import prepare

    args, env = prepare(tmp_path, "recipe", "release", ROOT)
    base = tmp_path / "packages"
    selection = tmp_path / "requests"
    name = base / "demo"
    if case == "empty":
        selection.touch()
    elif case == "broken":
        selection.symlink_to("missing")
    elif case == "comments":
        selection.write_bytes(b" # only comments\r\n")
    elif case == "selected-none":
        selection.write_bytes(b"missing\n")
    elif case == "explicit-missing":
        env["usage_package"] = "missing"
    elif case == "symlink":
        (base / "bad").symlink_to(tmp_path)
        env["usage_package"] = "bad"
    elif case == "invalid-words":
        env["usage_package"] = "'unterminated"
    elif case == "space":
        name.rename(base / "space name")
        env["usage_package"] = "'space name' 'space name'"
    elif case == "json":
        env["usage_json"] = "true"
    elif case in {"apply-json", "apply-list"}:
        env.update(usage_apply="true")
        env["usage_json" if case == "apply-json" else "usage_list_outdated"] = "true"
    elif case == "no-sums":
        env["usage_no_update_checksums"] = "true"
    elif case == "git-malformed":
        (name / ".nvchecker.toml").write_text("invalid [")
    elif case == "manual":
        (name / "update-ffmpeg-ref.sh").touch()
        env["usage_apply"] = "true"
    proc = subprocess.run(args, cwd=tmp_path, env=env, capture_output=True, check=False)
    assert proc.returncode == status
    assert proc.stdout == (
        b"Manual update required: demo\n"
        b"  In recipe directory: bash ./update-ffmpeg-ref.sh --latest\n"
        b"  This synchronizes the tracked version, source revision, checksums and .SRCINFO.\n"
        if case == "manual"
        else b""
    )
    error = proc.stderr.replace(os.fsencode(tmp_path), b"<fixture>")
    if case == "git-malformed":
        # The TOML parser's error wording may change with Python releases.
        assert error.startswith(stderr.encode())
        assert len(error) > len(stderr)
    else:
        assert error == stderr.encode()


@pytest.mark.parametrize(
    "extra",
    [
        "space $'!",
        "escape\x1b\n",
        "unicode\N{NO-BREAK SPACE}",
        "invalid" + os.fsdecode(b"\xff"),
    ],
)
def test_rebuild_advice_is_relative(extra, tmp_path, monkeypatch, capsys):
    directory = tmp_path / extra / "demo"
    directory.mkdir(parents=True)
    (directory / "update-ffmpeg-ref.sh").touch()

    def check_version(args, *, check):
        assert args == ["pkgctl", "version", "check", "--verbose", directory]
        assert not check
        return subprocess.CompletedProcess(args, 2)

    monkeypatch.setattr(update.subprocess, "run", check_version)
    assert update.release(directory, [], tmp_path) == 0
    assert capsys.readouterr().out == (
        "Manual update required: demo\n"
        "  In recipe directory: bash ./update-ffmpeg-ref.sh --latest\n"
        "  This synchronizes the tracked version, source revision, checksums and .SRCINFO.\n"
    )
