# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 2 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pyalpm
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]


def command(*args: str, **kwargs) -> str:
    return subprocess.check_output(args, text=True, **kwargs).strip()


def compare(left: str, right: str) -> None:
    native = int(command("/usr/bin/vercmp", left, right))
    assert pyalpm.vercmp(left, right) == native


@pytest.mark.parametrize(
    ("left", "right"),
    [("1:1.0-1", "2.0-1"), ("1.0-2", "1.0-1"), ("2.0rc1", "2.0"), ("1.0-1", "1.0-1")],
)
def test_version_examples(left: str, right: str) -> None:
    compare(left, right)


versions = st.builds("{}:{}.{}-{}".format, *(st.integers(0, 100) for _ in range(4)))


@settings(max_examples=25, database=None, derandomize=True)
@given(versions, versions)
def test_versions_against_native(left: str, right: str) -> None:
    compare(left, right)


def desc(name: str, version: str) -> bytes:
    return f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n".encode()


def snapshot(directory: Path) -> dict[Path, bytes | None]:
    return {
        p.relative_to(directory): p.read_bytes() if p.is_file() else None
        for p in directory.rglob("*")
    }


def test_effective_config_and_isolated_databases(tmp_path: Path) -> None:
    root, database = tmp_path / "root", tmp_path / "package data"
    root.mkdir()
    local = database / "local" / "installed-demo-1.0-1"
    local.mkdir(parents=True)
    (local.parent / "ALPM_DB_VERSION").write_text("9\n")
    (local / "desc").write_bytes(desc("installed-demo", "1.0-1"))
    sync = database / "sync"
    sync.mkdir()
    with tarfile.open(sync / "first.db", "w:gz") as archive:
        data = desc("remote-demo", "2.0-1")
        member = tarfile.TarInfo("remote-demo-2.0-1/desc")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    include = tmp_path / "repositories.conf"
    include.write_text(
        "[first]\nServer = file:///unused\n[second]\nServer = file:///unused\n"
    )
    config = tmp_path / "pacman.conf"
    config.write_text(
        f"[options]\nRootDir = {root}\nDBPath = {database}\nInclude = {include}\n"
    )

    before = snapshot(tmp_path)
    pacman_conf = ("/usr/bin/pacman-conf", "--config", str(config))
    effective_root = command(*pacman_conf, "RootDir")
    effective_database = command(*pacman_conf, "DBPath")
    assert Path(effective_root) == root
    assert Path(effective_database) == database
    repositories = command(*pacman_conf, "--repo-list").splitlines()
    assert repositories == ["first", "second"]
    handle = pyalpm.Handle(effective_root, effective_database)
    for name in repositories:
        handle.register_syncdb(name, 0)
    assert handle.get_localdb().get_pkg("installed-demo").version == "1.0-1"
    first, second = handle.get_syncdbs()
    assert [first.name, second.name] == repositories
    assert first.get_pkg("remote-demo").version == "2.0-1"
    assert snapshot(tmp_path) == before


def test_independent_consumer_uses_toolkit_venv(tmp_path: Path) -> None:
    consumer = tmp_path / "consumer checkout"
    invocation = consumer / "recipes" / "demo"
    invocation.mkdir(parents=True)
    (consumer / "pyproject.toml").write_text(
        '[project]\nname = "consumer"\nversion = "1.0"\n'
    )
    venv = consumer / ".venv"
    command("/usr/bin/python", "-Im", "venv", "--without-pip", str(venv))
    poison = 'raise RuntimeError("consumer binding was used")\n'
    (consumer / "pyalpm.py").write_text(poison)
    site_packages = next((venv / "lib").glob("python*/site-packages"))
    (site_packages / "pyalpm.py").write_text(poison)
    config = consumer / "mise.toml"
    config.write_text(
        "[settings.task]\nrun_auto_install = false\n"
        f'[task_config]\nincludes = ["{ROOT}/.mise/tasks"]\n'
        '[vars]\npackaging_state_lock = "phase3-consumer"\n'
        f'[env]\nPACKAGES_DIR = "{invocation.parent}"\n'
        f'PACKAGES_FILE = "{consumer / "requested"}"\n'
        f'REPO_DIR = "{consumer / "archives"}"\n'
        f'REPO_DB = "{consumer / "missing.db"}"\n'
    )
    (invocation / "PKGBUILD").touch()
    (invocation / ".SRCINFO").write_text(
        "pkgbase = demo\npkgver = 1\npkgrel = 1\npkgname = demo\n"
    )
    (consumer / "requested").write_text("demo\n")
    env = dict(
        os.environ,
        VIRTUAL_ENV=str(venv),
        UV_PROJECT_ENVIRONMENT=str(venv),
        PYTHONPATH=str(consumer),
        PATH=f"{venv / 'bin'}:{os.environ['PATH']}",
        MISE_STATE_DIR=str(tmp_path / "mise-state"),
        MISE_CACHE_DIR=str(tmp_path / "mise-cache"),
        MISE_CONFIG_DIR=str(tmp_path / "mise-config"),
        MISE_DATA_DIR=str(tmp_path / "mise-data"),
    )
    command("mise", "trust", str(config), cwd=consumer, env=env)
    before = snapshot(consumer)
    output = command("mise", "run", "doctor", "--python", cwd=invocation, env=env)
    assert str(ROOT / ".venv") in output
    assert str(venv) not in output
    for arguments in ((), (".",)):
        output = command("mise", "run", "pkg:plan", *arguments, cwd=invocation, env=env)
        assert output == f"demo\t{invocation}"
    assert snapshot(consumer) == before


def test_sync_rejects_an_unqualified_python_minor(tmp_path: Path) -> None:
    # Model a new system minor by moving the checkout's supported window.
    files = (
        ".mise/lib/task.sh",
        ".mise/lib/python-env.sh",
        ".mise/scripts/python-ready.py",
        ".mise/tasks/py/sync",
        "uv.lock",
    )
    for relative in files:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    project = tmp_path / "pyproject.toml"
    project.write_text(
        (ROOT / project.name).read_text().replace('"==3.14.*"', '"==3.15.*"')
    )

    before = snapshot(tmp_path)
    result = subprocess.run(
        ["/usr/bin/bash", tmp_path / ".mise/tasks/py/sync"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "review a new Python minor before provisioning" in result.stderr
    assert snapshot(tmp_path) == before
