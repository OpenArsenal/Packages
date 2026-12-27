# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise pkg:build metadata refresh with real makepkg and offline archives."""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib"))
from pkg import build, planner_cli, refresh


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    monkeypatch.delenv("usage_refresh_checksums", raising=False)
    monkeypatch.delenv("REPO_DB", raising=False)
    monkeypatch.setenv("PACKAGES_DIR", str(tmp_path))
    directory = tmp_path / "example"
    directory.mkdir()
    monkeypatch.setenv("SRCDEST", str(directory))
    (directory / "PKGBUILD").write_text(
        "pkgname=test-backend\npkgver=1.0\npkgrel=1\narch=(any)\n"
        'depends=("test-core=${pkgver}")\n'
        'source=("backend-${pkgver}.tar.gz::https://example.invalid/v${pkgver}.tar.gz")\n'
        f"sha256sums=('{hashlib.sha256(b'old').hexdigest()}')\n"
        "package() { :; }\n"
    )
    (directory / ".SRCINFO").write_bytes(refresh.generate_info(directory))
    (directory / "backend-1.1.tar.gz").write_bytes(b"new")
    return directory


def bump(recipe):
    buildfile = recipe / "PKGBUILD"
    buildfile.write_text(buildfile.read_text().replace("pkgver=1.0", "pkgver=1.1"))


def test_build_updates_before_resolution_and_plan_is_read_only(recipe, monkeypatch):
    bump(recipe)
    info = recipe / ".SRCINFO"
    old = info.read_bytes()
    monkeypatch.setattr(
        planner_cli,
        "native_availability",
        lambda targets: {t: t == "test-core=1.1" for t in targets},
    )
    calls = []
    monkeypatch.setattr(build, "execute", lambda paths: calls.append(paths) or 0)
    assert build.main("plan", "true", ["example"]) == 1
    assert info.read_bytes() == old
    assert build.main("build", "true", ["test-backend"]) == 0
    assert calls == [(str(recipe),)]
    assert "depends = test-core=1.1" in info.read_text()
    assert hashlib.sha256(b"new").hexdigest() in info.read_text()
    assert refresh.generate_info(recipe) == info.read_bytes()
    assert not refresh.refresh(recipe)


def test_explicit_refresh_only_for_same_release(recipe, monkeypatch):
    (recipe / "backend-1.0.tar.gz").write_bytes(b"replacement")
    buildfile = recipe / "PKGBUILD"
    previous = buildfile.read_bytes()
    (recipe / ".SRCINFO").unlink()
    assert refresh.refresh(recipe)
    assert buildfile.read_bytes() == previous
    monkeypatch.setenv("usage_refresh_checksums", "true")
    assert refresh.refresh(recipe)
    assert hashlib.sha256(b"replacement").hexdigest() in buildfile.read_text()


@pytest.mark.parametrize("failure", ["updpkgsums", "printsrcinfo"])
def test_failed_refresh_leaves_originals(recipe, monkeypatch, failure):
    bump(recipe)
    saved = {p.name: p.read_bytes() for p in recipe.iterdir()}
    real = subprocess.run

    def fail(args, **kwargs):
        if args[0] == failure or (failure == "printsrcinfo" and "-p" in args):
            raise subprocess.CalledProcessError(1, args)
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(build, "execute", lambda paths: pytest.fail("started build"))
    assert build.main("build", "true", ["example"]) == 1
    assert saved == {p.name: p.read_bytes() for p in recipe.iterdir()}


@pytest.mark.parametrize(
    "edit",
    [
        (b"example.invalid", b"host1.0.invalid"),
        (b"sha256sums = ", b"sha256sums = SKIP\n# "),
        (b"source = ", b"source = extra.patch\nsource = "),
        (b"https://", b"git+https://"),
        (b"backend-1.0.tar.gz", b"latest.tar.gz"),
    ],
)
def test_ambiguous_bumps_do_not_rehash(recipe, edit):
    previous = (recipe / ".SRCINFO").read_bytes().replace(*edit)
    current = previous.replace(b"1.0", b"1.1")
    assert not refresh.release_bump(previous, current)


@pytest.mark.parametrize(
    "source",
    [
        b"https://example.invalid/app-11.0.tar.gz",
        b"https://example.invalid/app-1.0.5.tar.gz",
        b"app-1.0.tar.gz::https://example.invalid/v11.0/src.tar.gz",
        b"https://example.invalid/app-1.0.tar.gz?api=1.0",
        b"https://example.invalid/app-1.0.tar.gz#rev1.0",
    ],
)
def test_partial_versions_and_url_suffixes_require_opt_in(source):
    previous = b"pkgver = 1.0\nsource = " + source + b"\nsha256sums = " + b"a" * 64
    assert not refresh.release_bump(previous, previous.replace(b"1.0", b"1.1"))


@pytest.mark.parametrize("field", ["pkgname", "provides"])
@pytest.mark.parametrize("fallback", [False, True])
def test_build_refuses_stale_target(recipe, monkeypatch, field, fallback, capsys):
    info = recipe / ".SRCINFO"
    current = info.read_bytes()
    stale = current + f"{field} = retired-output\n".encode()
    info.write_bytes(stale)
    if fallback:
        other = recipe.parent / "zz-backup"
        other.mkdir()
        (other / "PKGBUILD").touch()
        (other / ".SRCINFO").write_bytes(stale)
    monkeypatch.setattr(build, "execute", lambda paths: pytest.fail("started build"))
    monkeypatch.setattr(
        planner_cli, "native_availability", lambda targets: pytest.fail("host lookup")
    )
    assert build.main("build", "true", ["retired-output"]) == 1
    message = "provider changed" if fallback else "no local package provides"
    assert message in capsys.readouterr().err
    assert info.read_bytes() == current


@pytest.mark.parametrize("filename", ["PKGBUILD", ".SRCINFO"])
def test_unchanged_refresh_checks_for_concurrent_edits(recipe, monkeypatch, filename):
    def generate(directory):
        original = (directory / ".SRCINFO").read_bytes()
        (directory / filename).write_bytes(b"concurrent edit\n")
        return original

    monkeypatch.setattr(refresh, "generate_info", generate)
    with pytest.raises(ValueError, match="recipe changed during update"):
        refresh.refresh(recipe)
    assert (recipe / filename).read_bytes() == b"concurrent edit\n"


@pytest.mark.parametrize("task", ["build", "build-selected"])
def test_refresh_scope_excludes_dependencies_and_saved_selections(
    recipe, monkeypatch, task
):
    dependency = recipe.parent / "core"
    dependency.mkdir()
    (dependency / "PKGBUILD").touch()
    (dependency / ".SRCINFO").write_text(
        "pkgbase = core\npkgver = 1.0\npkgrel = 1\npkgname = test-core\n"
    )
    seen = []
    plans = []
    monkeypatch.setattr(build, "refresh", lambda path: seen.append(path) or False)
    monkeypatch.setattr(build, "execute", lambda paths: plans.append(paths) or 0)
    monkeypatch.setattr(
        planner_cli,
        "native_availability",
        lambda targets: dict.fromkeys(targets, False),
    )
    assert build.main(task, "false", ["test-backend"]) == 0
    assert plans == [(str(dependency), str(recipe))]
    assert seen == ([recipe] if task == "build" else [])
