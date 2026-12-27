# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import locale
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

LIB = Path(__file__).resolve().parents[2] / ".mise/lib"
sys.path.insert(0, str(LIB))
from pkg import build, planner_cli
from repo import publication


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


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    path = tmp_path / os.fsdecode(b"recipe with spaces\tand newline\nraw-\xff")
    path.mkdir()
    (path / "PKGBUILD").touch()
    (path / ".SRCINFO").write_text(
        "pkgbase = demo\npkgver = 1\npkgrel = 1\npkgname = demo\n"
    )
    monkeypatch.setenv("PACKAGES_DIR", str(tmp_path))
    monkeypatch.setenv("REPO_DIR", str(tmp_path / "served repo"))
    monkeypatch.setenv("REPO_DB", str(tmp_path / "served repo/local.db"))
    monkeypatch.setenv("CHROOT_DIR", str(tmp_path / "chroot"))
    monkeypatch.delenv("REPO_BASE", raising=False)
    # This fixture uses a placeholder PKGBUILD with a fixed metadata snapshot.
    monkeypatch.setattr(
        "pkg.refresh.generate_info", lambda d: (d / ".SRCINFO").read_bytes()
    )
    previous = locale.setlocale(locale.LC_COLLATE)
    yield path
    locale.setlocale(locale.LC_COLLATE, previous)


def test_failed_planner_preserves_status_without_setup(monkeypatch, capsys):
    error = build.Diagnostic(planner_cli.Failure.NATIVE, "error: failed plan", 47)
    monkeypatch.setattr(build, "completed_plan", lambda *_: error)
    monkeypatch.setattr(build, "execute", lambda *_: pytest.fail("executed"))
    assert build.main("build", "false", ["demo"]) == 47
    assert capsys.readouterr().err == "error: failed plan\n"


@pytest.mark.parametrize(
    ("result", "status", "message"),
    [
        (0, 0, "No packages need building."),
        (None, 2, "invalid vercmp result"),
        (RuntimeError(), 2, "unable to compare package versions"),
    ],
)
def test_comparison_before_setup(recipe, monkeypatch, capsys, result, status, message):
    published = planner_cli.Published((("demo", "1-1"),))
    monkeypatch.setattr(planner_cli, "read_records", lambda _: published)
    compare = Mock(side_effect=[result])
    monkeypatch.setattr(planner_cli.pyalpm, "vercmp", compare)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("provisioned"))
    assert build.main("build", "false", [str(recipe)]) == status
    compare.assert_called_once_with("1-1", "1-1")
    output = capsys.readouterr()
    assert message in (output.err if status else output.out)


@pytest.mark.parametrize("stage", ["initial", "refresh"])
def test_chroot_failure_stops_the_plan(recipe, tmp_path, monkeypatch, stage):
    second = tmp_path / "second"
    second.mkdir()
    (second / "PKGBUILD").touch()
    enable = Mock(side_effect=[47] if stage == "initial" else [0, 48])
    publish = Mock(return_value=0)
    refresh = Mock(return_value=0)
    setup = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", setup)
    monkeypatch.setattr(build, "enable_repo", enable)
    monkeypatch.setattr(build, "build_recipe", publish)
    monkeypatch.setattr(build.host, "main", refresh)
    message = "configure" if stage == "initial" else "refresh"
    with pytest.raises(ValueError, match=message):
        build.execute((str(recipe), str(second)))
    if stage == "initial":
        publish.assert_not_called()
    else:
        publish.assert_called_once_with(
            recipe, Path(os.environ["REPO_DIR"]), os.environ["REPO_DB"]
        )
    refresh.assert_not_called()


@pytest.mark.parametrize("mode", ["new", "same", "stale", "failed", "outside"])
def test_build_publication(recipe, tmp_path, monkeypatch, capfd, mode):
    repo = Path(os.environ["REPO_DIR"])
    repo.mkdir()
    db = Path(os.environ["REPO_DB"])
    old = repo / "demo-1-1-any.pkg.tar.zst"
    old.touch()
    os.utime(old, (1, 1))
    output = old if mode == "same" else repo / "demo-2-1-any.pkg.tar.zst"
    markers = tmp_path / "markers"
    markers.mkdir()
    monkeypatch.setenv("TMPDIR", str(markers))
    monkeypatch.setenv("PATH", "/usr/bin")
    write = Mock(return_value=0)
    refresh = Mock(return_value=0)
    monkeypatch.setattr(publication, "native_write", write)
    monkeypatch.setattr(build.host, "main", refresh)
    monkeypatch.setattr(build, "enable_repo", lambda: 0)
    run = subprocess.run

    def native(args, **kwargs):
        if args[0] in {"mktemp", "mkdir", "rm", "sort"}:
            return run(args, **kwargs)
        if args[0] == "mise":
            return subprocess.CompletedProcess(args, 0)
        if args[0] == "makechrootpkg":
            assert kwargs["cwd"] == recipe
            assert kwargs["env"]["PKGDEST"] == str(repo)
            (marker,) = markers.iterdir()
            if mode == "outside":
                db.write_bytes(b"original database")
                output.symlink_to(tmp_path / "outside")
            if mode != "stale":
                output.write_bytes(b"new build")
                stamp = marker.stat().st_mtime_ns + 10**9
                os.utime(output, ns=(stamp, stamp))
            return subprocess.CompletedProcess(args, 7 if mode == "failed" else 0)
        assert args[:3] == ["pacman", "-Qp", "--"]
        rows = [b"demo 1-1\n" if Path(p) == old else b"demo 2-1\n" for p in args[3:]]
        return subprocess.CompletedProcess(args, 0, b"".join(rows), b"")

    monkeypatch.setattr(subprocess, "run", native)
    status = build.main("build", "false", [str(recipe)])
    assert not list(markers.iterdir())
    if mode in ("new", "same"):
        assert status == 0
        write.assert_called_once_with("repo-add", str(db), [str(output)])
        refresh.assert_called_once_with("refresh-sync")
    else:
        assert status == 1
        expected = {
            "stale": "no new archive found",
            "failed": "exit 7",
            "outside": "copy the archive into",
        }
        assert expected[mode] in capfd.readouterr().err
        write.assert_not_called()
        refresh.assert_not_called()
        if mode == "outside":
            assert db.read_bytes() == b"original database"
