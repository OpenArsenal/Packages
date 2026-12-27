# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import os
import shutil
import subprocess
import sys
import tarfile

import pytest
from planner_reference import CASES, ROOT, inputs
from test_native import snapshot
from workflow_fixture import stub_build_metadata

SCRIPT = ROOT / ".mise/lib/pkg/planner_cli.py"
sys.path.insert(0, str(SCRIPT.parent))

from planner_cli import native_availability
from planner_core import Diagnostic, Failure


def desc(name, version="1-1", arch="any", provides=None, group=None):
    fields = {
        "NAME": name,
        "VERSION": version,
        "ARCH": arch,
        "FILENAME": f"{name}-{version}-{arch}.pkg.tar.zst",
        "PROVIDES": provides,
        "GROUPS": group,
    }
    return "".join(
        f"%{key}%\n{value}\n\n" for key, value in fields.items() if value
    ).encode()


def archive(path, **packages):
    with tarfile.open(path, "w:gz") as stream:
        for name, data in packages.items():
            member = tarfile.TarInfo(f"{name}/desc")
            member.size = len(data)
            stream.addfile(member, io.BytesIO(data))


def fixture(tmp_path, options="SigLevel = Never"):
    root, database = tmp_path / "root", tmp_path / "db with spaces"
    root.mkdir()
    sync = database / "sync"
    sync.mkdir(parents=True)
    local = database / "local"
    local.mkdir()
    (tmp_path / "keyring").mkdir(mode=0o700)
    (local / "ALPM_DB_VERSION").write_text("9\n")
    for name in ("second-provider", "installed-only"):
        (local / f"{name}-1-1").mkdir()
        (local / f"{name}-1-1/desc").write_bytes(desc(name))
    conf = tmp_path / "pacman.conf"
    conf.write_text(
        f"[options]\nRootDir = {root}\nDBPath = {database}\n"
        f"Architecture = x86_64\nGPGDir = {tmp_path / 'keyring'}\n{options}\n"
        "[stable]\n[other]\nUsage = Upgrade\n[info]\nUsage = Search\n"
    )
    archive(
        sync / "stable.db",
        **{
            "real-1-1": desc("real", arch="aarch64"),
            "first-provider-1-1": desc(
                "first-provider", provides="virtual=2", group="bundle"
            ),
        },
    )
    archive(
        sync / "other.db",
        **{
            "real-3-1": desc("real", "3-1"),
            "second-provider-1-1": desc(
                "second-provider", arch="aarch64", provides="virtual=2"
            ),
            "upgrade-only-1-1": desc("upgrade-only"),
        },
    )
    archive(sync / "info.db", **{"browse-1-1": desc("browse", group="search-group")})
    return sync, conf


def test_native_precedence_and_cached_reads(tmp_path):
    _, conf = fixture(tmp_path)
    before = snapshot(tmp_path)
    expected = {
        "real": False,  # wrong architecture in the first repository remains first
        "real>=2": True,
        "virtual>=2": False,  # installed name prefers the wrong-arch sync provider
        "stable/virtual>=2": True,
        "virtual>2": False,
        "upgrade-only": True,
        "browse": False,
        "info/browse": True,
        "unlisted/browse": False,
        "installed-only": False,
        "bundle": True,
        "search-group": True,
        "missing": False,
    }
    assert native_availability(expected, config=conf) == expected
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("damage", ["missing", "broken", "partial"])
def test_corrupt_cache_is_not_a_miss(tmp_path, damage):
    sync, conf = fixture(tmp_path)
    if damage == "missing":
        (sync / "other.db").unlink()
    elif damage == "broken":
        (sync / "other.db").write_bytes(b"not an archive")
    else:
        archive(sync / "other.db", **{"uncounted-1-1": b"%NAME%\nuncounted\n\n"})
    before = snapshot(tmp_path)
    result = native_availability(("real",), config=conf)["real"]
    assert isinstance(result, Diagnostic)
    assert result.kind == Failure.NATIVE
    assert snapshot(tmp_path) == before


def test_required_signatures_on_empty_cache(tmp_path):
    sync, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseRequired")
    keyring = tmp_path / "keyring"

    def gpg(*args):
        subprocess.run(
            [
                "gpg",
                "--homedir",
                str(keyring),
                "--batch",
                "--no-default-keyring",
                "--keyring",
                str(keyring / "pubring.gpg"),
                *args,
            ],
            check=True,
            capture_output=True,
        )

    gpg(
        "--pinentry-mode",
        "loopback",
        "--passphrase",
        "",
        "--quick-gen-key",
        "Planner fixture <fixture@example.invalid>",
        "ed25519",
        "sign",
        "0",
    )
    archive(sync / "info.db")  # Invalid and empty both look empty through pkgcache.
    for db in sync.glob("*.db"):
        gpg("--detach-sign", str(db))
    before = snapshot(tmp_path)
    assert native_availability(("real>=2",), config=conf) == {"real>=2": True}
    assert snapshot(tmp_path) == before
    (sync / "info.db.sig").write_bytes(b"not a signature")
    before = snapshot(tmp_path)
    error = native_availability(("real>=2",), config=conf)["real>=2"]
    assert isinstance(error, Diagnostic)
    assert error.kind == Failure.NATIVE
    assert snapshot(tmp_path) == before


def test_preview_uses_trusted_toolkit_and_skips_unneeded_host(tmp_path):
    case = next(case for case in CASES if case["case"].startswith("forced alias"))
    work = tmp_path / "consumer repo"
    work.mkdir()
    recipes = inputs(case, work)
    invocation = work / "subdirectory"
    invocation.mkdir()
    (work / "pyproject.toml").write_text('[project]\nname = "other"\nversion = "1.0"')
    (work / "planner_core.py").write_text('raise RuntimeError("untrusted planner")')
    (work / "pyalpm.py").write_text('raise RuntimeError("untrusted binding")')
    (work / "pacman-conf").write_text("#!/bin/bash\nexit 97\n")
    (work / "pacman-conf").chmod(0o700)
    env = {
        **os.environ,
        "LC_ALL": "C",
        "CARCH": "x86_64",
        "PATH": f"{work}:{os.environ['PATH']}",
        "PYTHONPATH": str(work),
        "VIRTUAL_ENV": str(work / ".venv"),
        "PACKAGES_DIR": str(recipes),
        "REPO_DB": str(work / "repo.db"),
    }
    flags = [
        sys.executable,
        "-IB",
        SCRIPT.with_name("build.py"),
        "plan",
        "true",
        *case["selected"],
    ]
    result = subprocess.run(
        flags, env=env, cwd=invocation, capture_output=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        os.fsencode(case["stdout"].replace("{root}", str(recipes))),
        b"",
    )


def build_invocation(tmp_path):
    recipes = tmp_path / "recipes"
    package = recipes / "demo"
    package.mkdir(parents=True)
    (package / "PKGBUILD").touch()
    (package / ".SRCINFO").write_text(
        "pkgbase = demo\npkgver = 1\npkgrel = 1\npkgname = demo\n"
    )
    commands = tmp_path / "bin"
    commands.mkdir()
    stub_build_metadata(commands)
    calls = tmp_path / "setup-was-called"
    guard = commands / "guard"
    guard.write_text("""#!/usr/bin/python3 -IB
import os
import sys

command = [os.path.basename(sys.argv[0]), *sys.argv[1:]]
with open(os.environ["SETUP_WAS_CALLED"], "a") as log:
    print(*command, file=log)
if command == ["mise", "run", "repo:create"]:
    sys.exit(int(os.environ.get("FIXTURE_REPO_STATUS", "97")))
if command == ["mise", "run", "chroot:create"]:
    sys.exit(47)
sys.exit(98)
""")
    guard.chmod(0o700)
    for name in ("mise", "uv", "uvx", "makechrootpkg", "repo-add", "sudo", "pacman"):
        (commands / name).symlink_to("guard")
    env = {
        **os.environ,
        "PATH": f"{commands}:{os.environ['PATH']}",
        "SETUP_WAS_CALLED": str(calls),
        "PACKAGES_DIR": str(recipes),
        "REPO_DIR": str(tmp_path / "published"),
        "REPO_DB": str(tmp_path / "published.db"),
        "CHROOT_DIR": str(tmp_path / "chroot"),
        "usage_package": "demo",
    }
    return env, package, calls


@pytest.mark.parametrize("missing", [True, False], ids=["missing", "stale"])
def test_production_build_refuses_unready_toolkit(tmp_path, missing):
    env, _, calls = build_invocation(tmp_path)
    toolkit = tmp_path / "toolkit"
    shutil.copytree(ROOT / ".mise/lib", toolkit / ".mise/lib")
    for relative in (
        "pyproject.toml",
        "uv.lock",
        ".mise/tasks/pkg/build",
    ):
        destination = toolkit / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)
    if not missing:
        venv = toolkit / ".venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin/python").symlink_to("/usr/bin/python")
        (venv / ".toolkit-ready").write_text('{"project_sha256": "stale fixture"}\n')
    result = subprocess.run(
        [toolkit / ".mise/tasks/pkg/build"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "Python environment not ready" in result.stderr
    if not missing:
        assert "dependency configuration changed" in result.stderr
    assert not calls.exists()


@pytest.mark.parametrize("task", ["build", "build-selected"])
@pytest.mark.parametrize("repo_status", [46, 0])
def test_production_build_stops_at_failed_setup(tmp_path, task, repo_status):
    env, package, calls = build_invocation(tmp_path)
    env["FIXTURE_REPO_STATUS"] = str(repo_status)
    if task == "build":
        env["usage_package"] = str(package)
    else:
        env.pop("usage_package")
        selection = tmp_path / "selected"
        selection.write_text("demo\n")
        env["PACKAGES_FILE"] = str(selection)
    result = subprocess.run(
        [ROOT / ".mise/tasks/pkg" / task],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == (repo_status or 47), result.stderr
    expected = ["mise run repo:create"]
    if not repo_status:
        expected.append("mise run chroot:create")
    assert calls.read_text().splitlines() == expected
    assert not (tmp_path / "published").exists()


def test_production_build_cannot_provision_after_unsupported_trust(tmp_path):
    env, package, calls = build_invocation(tmp_path)
    (package / ".SRCINFO").write_text(
        "pkgbase = demo\npkgver = 1\npkgrel = 1\ndepends = real>=2\npkgname = demo\n"
    )
    _, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseRequired")
    (tmp_path / "keyring/gpg.conf").write_text("trust-model tofu\n")
    wrapper = tmp_path / "bin/pacman-conf"
    wrapper.write_text(
        '#!/bin/bash\nexec /usr/bin/pacman-conf --config "$FIXTURE_CONF" "$@"\n'
    )
    wrapper.chmod(0o700)
    env["FIXTURE_CONF"] = str(conf)
    result = subprocess.run(
        [ROOT / ".mise/tasks/pkg/build"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and not result.stdout
    assert "unsupported active GnuPG trust model: tofu" in result.stderr
    assert not calls.exists()


@pytest.mark.parametrize("case", CASES, ids=[case["case"] for case in CASES])
def test_cli_against_recorded_contract(case, tmp_path):
    recipes = inputs(case, tmp_path)
    sync, conf = fixture(tmp_path)
    archive(
        sync / "stable.db", **{"candidate-1-1": desc("candidate", provides="api=1")}
    )
    wrapper = tmp_path / "pacman-conf"
    wrapper.write_text(
        '#!/bin/bash\nexec /usr/bin/pacman-conf --config "$PLANNER_FIXTURE_CONFIG" "$@"\n'
    )
    wrapper.chmod(0o700)
    env = {
        **os.environ,
        "LC_ALL": "C",
        "CARCH": "x86_64",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "PACKAGES_DIR": str(recipes),
        "REPO_DB": str(tmp_path / "repo.db"),
        "PLANNER_FIXTURE_CONFIG": str(conf),
    }
    force = str(case.get("force", False)).lower()
    flags = [
        sys.executable,
        "-IB",
        SCRIPT.with_name("build.py"),
        "plan",
        force,
        *case["selected"],
    ]
    current = subprocess.run(
        flags, env=env, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    if case["case"] == "forced recipe with missing output baseline gap":
        assert (current.returncode, current.stdout, current.stderr) == (
            1,
            "",
            f"error: package declares no valid outputs: {recipes}/app\n",
        )
    else:
        assert (current.returncode, current.stdout, current.stderr) == (
            case["status"],
            case["stdout"].replace("{root}", str(recipes)),
            case["stderr"].replace("{root}", str(recipes)),
        )
