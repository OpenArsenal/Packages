# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/aur"))
import import_recipe


@pytest.mark.parametrize(
    "case",
    [
        "arrived",
        "replaced",
        "removed",
        "post_backup",
        "restore_fails",
        "interrupt",
        "int_after_install",
        "symlink",
        "invalid",
        "partial",
    ],
)
def test_import_race_and_recovery(tmp_path, case):
    commands = tmp_path / "bin"
    commands.mkdir()
    packages = tmp_path / "recipes"
    packages.mkdir()
    target = packages / "demo"
    if case != "arrived":
        target.mkdir()
        (target / "original").write_text("keep")
    git = commands / "git"
    git.write_text("""#!/usr/bin/bash
set -eu
stage="${@: -1}"
mkdir -p "$stage"
echo 'touch "$BASE/executed"' >"$stage/PKGBUILD"
case "$CASE" in
    replaced|removed) mv "$PACKAGES_DIR/demo" "$BASE/earlier" ;;
esac
case "$CASE" in
    arrived|replaced) mkdir "$PACKAGES_DIR/demo"; touch "$PACKAGES_DIR/demo/competing" ;;
    symlink) rm "$stage/PKGBUILD"; ln -s "$BASE/outside" "$stage/PKGBUILD" ;;
    invalid) rm "$stage/PKGBUILD"; mkdir "$stage/PKGBUILD" ;;
    partial) exit 77 ;;
esac
""")
    git.chmod(0o755)
    mv = commands / "mv"
    mv.write_text("""#!/usr/bin/bash
set -eu
src="${@: -2:1}"
target="${@: -1}"
if [[ "$src" == */.import.* ]]; then
    case "$CASE" in
        post_backup|restore_fails) mkdir "$target"; touch "$target/competing" ;;
        interrupt) /usr/bin/mv "$@"; kill -TERM "$PPID"; exit 0 ;;
        int_after_install) /usr/bin/mv "$@"; kill -INT "$PPID"; exit 0 ;;
    esac
fi
exec /usr/bin/mv "$@"
""")
    mv.chmod(0o755)
    (tmp_path / "outside").write_text("outside")
    proc = subprocess.run(
        [ROOT / ".mise/tasks/aur/import"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{commands}:/usr/bin",
            "PACKAGES_DIR": str(packages),
            "BASE": str(tmp_path),
            "usage_packages": "demo",
            "usage_source": "aur",
            "usage_force": "true",
            "CASE": case,
        },
        capture_output=True,
        check=False,
    )
    assert proc.returncode == {"interrupt": 143, "int_after_install": 130}.get(case, 1)
    assert (
        not (tmp_path / "executed").exists()
        and (tmp_path / "outside").read_text() == "outside"
    )
    if case in {"arrived", "replaced", "post_backup", "restore_fails"}:
        assert (target / "competing").is_file()
    if case in {"replaced", "removed"}:
        assert (tmp_path / "earlier/original").read_text() == "keep"
    if case in {"post_backup", "restore_fails", "interrupt", "int_after_install"}:
        (backup,) = packages.glob(".import-backup.*/original")
        assert (backup / "original").read_text() == "keep"
        assert os.fsencode(backup) in proc.stderr
    if case in {"symlink", "invalid", "partial"}:
        assert (target / "original").read_text() == "keep"
    assert not list(packages.glob(".import.*"))


def test_sources_do_not_evaluate_shell_words():
    assert import_recipe.sources("https://example.invalid/it's/demo.git/", "aur") == (
        "demo",
        ("https://example.invalid/it's/demo.git",),
    )
    assert import_recipe.sources(
        "https://archlinux.org/packages/core/any/demo/", "aur"
    )[1] == ("https://gitlab.archlinux.org/archlinux/packaging/packages/demo.git",)
    with pytest.raises(ValueError):
        import_recipe.sources("https://example.invalid/..", "auto")


def test_multiple_imports_preserve_partial_progress(tmp_path):
    import json

    from test_maintenance_contract import prepare

    task, env = prepare(tmp_path, "aur", "import", ROOT)
    (tmp_path / "packages/existing").mkdir()
    env["usage_packages"] = "first existing last"
    result = subprocess.run(
        task, env=env, cwd=tmp_path, capture_output=True, check=False
    )
    assert result.returncode == 1
    assert (tmp_path / "packages/first/PKGBUILD").is_file()
    assert b"already exists" in result.stderr
    assert not (tmp_path / "packages/last").exists()
    assert not (tmp_path / "executed").exists()
    [clone] = (tmp_path / "calls").read_text().splitlines()
    assert json.loads(clone)[1][-2] == "https://aur.archlinux.org/first.git"


def test_os_error_starting_install_restores_original(tmp_path, monkeypatch):
    target = tmp_path / "demo"
    target.mkdir()
    (target / "keep").touch()
    run = subprocess.run

    def invoke(args, **kwargs):
        if args[0] == "git":
            (args[-1] / "PKGBUILD").touch()
            return subprocess.CompletedProcess(args, 0)
        if args[:2] == ["mv", "-nT"] and args[-2].name.startswith(".import."):
            raise OSError("fixture process limit")
        return run(args, **kwargs)

    monkeypatch.setattr(import_recipe.subprocess, "run", invoke)
    with pytest.raises(SystemExit):
        import_recipe.import_one(tmp_path, "demo", "aur", True)
    assert (target / "keep").is_file()
    assert not list(tmp_path.glob(".import*"))
