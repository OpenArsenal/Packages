# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import fcntl
import json
import os
import shutil
import subprocess
import time

import pytest
from test_repo_contract import REFERENCE, ROOT
from test_repo_records import archive
from workflow_fixture import stub_build_metadata


def consumer(cwd, toolkit, resource, lock, **overrides):
    cwd.mkdir()
    settings = {
        "REPO_NAME": "custom",
        "REPO_DIR": resource / "repo",
        "REPO_DB": resource / "repo/custom.db",
        "REPO_SIG_LEVEL": "Required TrustedOnly",
        "PACKAGES_DIR": resource / "recipes",
        "PACKAGES_FILE": resource / "requested",
        "CHROOT_DIR": resource / "build root",
        "FIXTURE": resource,
        "CASE": "lock",
        **overrides,
    }
    (cwd / "mise.toml").write_text(
        "[settings.task]\nrun_auto_install=false\n[task_config]\nincludes=["
        + json.dumps(str(toolkit / ".mise/tasks"))
        + "]\n[vars]\n"
        + (f"packaging_state_lock={json.dumps(lock)}\n" if lock is not None else "")
        + "[env]\n"
        + "\n".join(
            f"{k} = {json.dumps(str(v))}" for k, v in settings.items() if v is not None
        )
        + "\n"
    )


def resource(path, *, published=True):
    (path / "repo").mkdir(parents=True)
    (path / "host/sync").mkdir(parents=True)
    (path / "host/sync/custom.db").touch()
    if published:
        (path / "repo/kept-1-1-any.pkg.tar.zst").touch()
    else:
        conf = path / "build root/root/etc/pacman.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text(
            f"[custom]\nSigLevel = Required TrustedOnly\nServer = file://{path}/repo\n"
        )
    archive(
        path / ("repo/custom.db" if published else "pending.db"),
        [
            (
                "kept/desc",
                b"%NAME%\nkept\n\n%VERSION%\n1-1\n\n%FILENAME%\nkept-1-1-any.pkg.tar.zst\n",
            )
        ],
    )
    recipe = path / "recipes/different"
    recipe.mkdir(parents=True)
    (recipe / "PKGBUILD").touch()
    (recipe / ".SRCINFO").write_text(
        "pkgbase = kept\npkgver = 1\npkgrel = 1\npkgname = kept\n"
    )
    (path / "requested").write_text("different\n")


def environment(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    stub_build_metadata(commands)
    for cmd in (
        "pacman",
        "repo-add",
        "repo-remove",
        "paccache",
        "pacman-conf",
        "sudo",
        "install",
        "id",
    ):
        (commands / cmd).symlink_to(REFERENCE / "mock-native")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("REPO_", "PACKAGES_", "CHROOT_", "usage_"))
    }
    return {
        **env,
        "MISE_OFFLINE": "true",
        "MISE_COLOR": "false",
        "MISE_QUIET": "false",
        "MISE_TASK_RUN_AUTO_INSTALL": "false",
        "MISE_TRUSTED_CONFIG_PATHS": str(tmp_path),
        "MISE_STATE_DIR": str(tmp_path / "state"),
        "MISE_CACHE_DIR": str(tmp_path / "cache"),
        "MISE_CONFIG_DIR": str(tmp_path / "config"),
        "TMPDIR": str(tmp_path),
        "PATH": f"{commands}:/usr/bin",
        "PYTHONPATH": str(tmp_path / "foreign"),
        "LC_ALL": "C",
    }


def invoke(cwd, env, *args):
    return subprocess.run(
        ["mise", "run", "--skip-tools", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def calls(res):
    return [json.loads(line) for line in (res / "calls").read_text().splitlines()]


def test_independent_consumer_policy_and_preview(tmp_path):
    res = tmp_path / "private resources"
    resource(res)
    cwd = tmp_path / "consumer checkout"
    consumer(cwd, ROOT, res, "domain")
    env = environment(tmp_path)
    config = invoke(cwd, env, "repo:config")
    assert config.returncode == 0, config.stderr
    assert config.stdout == (
        f"[custom]\nSigLevel = Required TrustedOnly\nServer = file://{res}/repo\n"
    )
    assert not (cwd / ".mise").exists()
    preview = invoke(cwd, env, "repo:update", "--dry-run", "--refresh-sync")
    assert preview.returncode == 0, preview.stderr
    assert preview.stdout == f"{res}/repo/kept-1-1-any.pkg.tar.zst\n"
    assert [row[0] for row in calls(res)] == ["pacman"]
    assert (res / "host/sync/custom.db").exists()


@pytest.mark.parametrize("key", ["REPO_SIG_LEVEL", "REPO_DIR"])
def test_included_tasks_supply_no_repository_defaults(tmp_path, key):
    cwd = tmp_path / "consumer"
    consumer(cwd, ROOT, tmp_path, "domain", **{key: None})
    result = invoke(cwd, environment(tmp_path), "repo:config")
    assert result.returncode != 0 and not result.stdout
    assert f"{key} not set" in result.stderr


@pytest.mark.parametrize("lock", [None, "", "invalid,lock"])
def test_invalid_consumer_lock_precedes_native_commands(tmp_path, lock):
    res = tmp_path / "resources"
    resource(res)
    cwd = tmp_path / "consumer"
    consumer(cwd, ROOT, res, lock)
    env = environment(tmp_path)
    for task in ("repo:maintain", "repo:update"):
        result = invoke(cwd, env, task)
        assert result.returncode != 0 and "lock" in result.stderr, result
        assert not (res / "calls").exists()


def test_preview_cannot_provision_a_missing_repository(tmp_path):
    cwd = tmp_path / "consumer"
    consumer(cwd, ROOT, tmp_path, "domain")
    result = invoke(
        cwd, environment(tmp_path), "repo:update", "--dry-run", "--refresh-sync"
    )
    assert result.returncode != 0 and not result.stdout
    assert f"unable to enumerate package archives in {tmp_path}/repo" in result.stderr
    assert not (tmp_path / "repo").exists()
    assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], ["-k", "2"]),
        (["--keep", "5", "--min-atime", "7d"], ["-k", "5", "--min-atime", "7d"]),
    ],
)
def test_prune_retention_flags_reach_paccache(tmp_path, flags, expected):
    res = tmp_path / "private resources"
    resource(res)
    cwd = tmp_path / "consumer"
    consumer(cwd, ROOT, res, "domain")
    result = invoke(cwd, environment(tmp_path), "repo:prune", *flags, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert [row[2:] for row in calls(res) if row[0] == "paccache"] == [
        ["-d", "-v", "-c", str(res / "repo"), *expected]
    ]


@pytest.mark.parametrize("fault", ["missing", "stale", "busy", "incompatible"])
def test_maintain_readiness_precedes_mutations(tmp_path, fault):
    toolkit = tmp_path / "toolkit"
    shutil.copytree(
        ROOT / ".mise", toolkit / ".mise", ignore=shutil.ignore_patterns("vendor")
    )
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copy2(ROOT / name, toolkit / name)
    if fault in ("stale", "incompatible"):
        (toolkit / ".venv/bin").mkdir(parents=True)
        (toolkit / ".venv/bin/python").symlink_to("/usr/bin/python")
        stamp = json.loads((ROOT / ".venv/.toolkit-ready").read_text())
        key = "project_sha256" if fault == "stale" else "libalpm_sha256"
        stamp[key] = "changed"
        (toolkit / ".venv/.toolkit-ready").write_text(json.dumps(stamp))
    res = tmp_path / "resource"
    resource(res)
    checkout = tmp_path / "consumer"
    consumer(checkout, toolkit, res, "domain")
    env = environment(tmp_path)
    fd = os.open(toolkit, os.O_DIRECTORY)
    try:
        if fault == "busy":
            fcntl.flock(fd, fcntl.LOCK_EX)
        result = invoke(checkout, env, "repo:maintain")
        diagnostic = {
            "missing": "missing .venv",
            "busy": "environment busy",
            "stale": "dependency configuration changed",
            "incompatible": "native ABI fingerprint changed",
        }[fault]
        assert result.returncode != 0 and diagnostic in result.stderr, result.stderr
        if fault == "missing":
            (toolkit / ".venv").mkdir()
            update = invoke(checkout, env, "update", "--json")
            assert update.returncode == 1 and not update.stdout
            assert "incomplete provisioning" in update.stderr
        assert not (res / "calls").exists()
    finally:
        os.close(fd)


def await_file(path, process, log, *, message=None):
    deadline = time.monotonic() + 60
    while not path.exists() or (message and message not in path.read_text()):
        assert process.poll() is None and time.monotonic() < deadline, log.read_text()
        time.sleep(0.05)


def watch_publication(commands):
    """Pause one writer and record database reads in the native call log."""
    original = commands / "original"
    original.mkdir()
    wrapper = commands / "watch"
    wrapper.write_text("""#!/usr/bin/python3 -IB
import json
import os
import sys
import time
from pathlib import Path

root = Path(os.environ["FIXTURE"])
name = Path(sys.argv[0]).name
args = sys.argv[1:]
if name == "bsdtar":
    with (root / "calls").open("a") as log:
        print(json.dumps([name, str(Path.cwd()), *args]), file=log)
    os.execv("/usr/bin/bsdtar", sys.argv)
if name == "makechrootpkg":
    assert Path.cwd() == root / "recipes/different"
    assert Path(os.environ["PKGDEST"]) == root / "repo"
    assert Path(os.environ["LOGDEST"]) == Path.cwd() / "logs"
    assert args[:2] == ["-r", os.environ["CHROOT_DIR"]] and "--cleanbuild" in args
    output = root / "repo/kept-1-1-any.pkg.tar.zst"
    output.touch()
    stamp = time.time_ns() + 10**9
    os.utime(output, ns=(stamp, stamp))
    sys.exit(0)
publish = name == "repo-add" and args != ["--help"]
sync = name == "pacman" and args == ["-Sy", "--noconfirm"]
if os.environ.get("HOLD") == name and (publish or sync):
    (root / "held").touch()
    deadline = time.monotonic() + 120
    while not (root / "release").exists():
        if time.monotonic() >= deadline:
            sys.exit(90)
        time.sleep(0.05)
pending = root / "pending.db"
if publish and pending.exists():
    db = root / "repo/custom.db"
    package = root / "repo/kept-1-1-any.pkg.tar.zst"
    assert args == ["--wait-for-lock", str(db), str(package)]
    pending.replace(db)
os.execv(Path(__file__).parent / "original" / name, sys.argv)
""")
    wrapper.chmod(0o755)
    for name in ("pacman", "repo-add", "bsdtar", "makechrootpkg"):
        target = commands / name
        if target.is_symlink():
            target.rename(original / name)
        target.symlink_to(wrapper)


@pytest.mark.parametrize(
    ("writer", "hold"),
    [
        ("repo:update", "repo-add"),
        ("repo:maintain", "repo-add"),
        ("repo:maintain", "pacman"),
        ("pkg:build", "repo-add"),
    ],
)
def test_lock_across_consumers(tmp_path, writer, hold):
    env = environment(tmp_path)
    watch_publication(tmp_path / "bin")
    building = writer == "pkg:build"
    shared, other = tmp_path / "shared", tmp_path / "other"
    for path in (shared, other):
        resource(path, published=not building)
    alias = tmp_path / "resource alias"
    alias.symlink_to(shared)
    owner, waiter, free = (tmp_path / n for n in ("owner", "waiter", "free"))
    consumer(owner, ROOT, shared, "shared-domain")
    consumer(waiter, ROOT, alias, "shared-domain")
    consumer(free, ROOT, other, "other-domain")
    read = ["pkg:plan"] if building else ["repo:prune", "--dry-run"]
    write = [writer, "different"] if building else [writer]
    args = ["timeout", "-k", "2", "180", "mise", "run", "--skip-tools"]
    log = tmp_path / "runner.log"
    output = tmp_path / "waiter.out"
    with (
        log.open("w") as stream,
        output.open("w") as stdout,
        subprocess.Popen(
            [*args, *write],
            cwd=owner,
            env={**env, "HOLD": hold},
            stdout=stream,
            stderr=stream,
        ) as first,
    ):
        try:
            await_file(shared / "held", first, log)
            before = calls(shared)
            with subprocess.Popen(
                [*args, *read], cwd=waiter, env=env, stdout=stdout, stderr=stream
            ) as second:
                try:
                    await_file(
                        log, second, log, message="waiting for lock shared-domain"
                    )
                    independent = invoke(free, env, *read)
                    assert independent.returncode == 0, independent.stderr
                    if building:
                        recipe = other / "recipes/different"
                        assert independent.stdout == f"different\t{recipe}\n"
                    else:
                        assert calls(other)[-1][0] == "paccache"
                    assert second.poll() is None and not output.stat().st_size
                    assert calls(shared) == before
                finally:
                    (shared / "release").touch()
                assert second.wait(60) == 0, log.read_text()
        finally:
            (shared / "release").touch()
        assert first.wait(60) == 0, log.read_text()
    assert output.read_text() == ""
    events = calls(shared)
    if not building:
        assert events.pop()[0] == "paccache"
    assert events.pop()[0] == "bsdtar"
    if writer == "repo:maintain":
        # The update, reconciliation and prune workers each inspect the database.
        assert [
            row[0]
            for row in events
            if row[0] in {"bsdtar", "repo-add", "paccache"} and row[2:] != ["--help"]
        ] == ["bsdtar", "repo-add", "bsdtar", "bsdtar", "paccache"]
    if writer == "repo:update":
        assert events[-1][0] == "repo-add"
    else:
        assert events[-1][0] == "pacman"
        assert events[-1][2:] == ["-Sy", "--noconfirm"]
        assert not (shared / "host/sync/custom.db").exists()
    if building:
        assert (shared / "recipes/different/logs").is_dir()
        assert (shared / "repo/kept-1-1-any.pkg.tar.zst").is_file()
        selected = invoke(waiter, env, "pkg:build-selected")
        assert selected.returncode == 0, selected.stderr
        assert selected.stdout == "No packages need building.\n"


def test_publisher_holds_checkout_lease_through_repo_add(tmp_path):
    toolkit = tmp_path / "toolkit"
    shutil.copytree(
        ROOT / ".mise", toolkit / ".mise", ignore=shutil.ignore_patterns("vendor")
    )
    shutil.copytree(ROOT / ".venv", toolkit / ".venv", symlinks=True)
    for name in ("uv.lock", "pyproject.toml"):
        shutil.copy2(ROOT / name, toolkit / name)
    res = tmp_path / "resources"
    resource(res)
    env = environment(tmp_path)
    binary = tmp_path / "bin/repo-add"
    binary.unlink()
    binary.write_text(
        '#!/bin/sh\n[ "$1" != --help ] || exit 0\ntouch "$FIXTURE/held"\nfor i in $(seq 1 600); do [ ! -e "$FIXTURE/release" ] || exit 0; sleep .05; done\nexit 98\n'
    )
    binary.chmod(0o755)
    env.update(
        REPO_DIR=str(res / "repo"),
        REPO_DB=str(res / "repo/custom.db"),
        FIXTURE=str(res),
        CASE="lease",
    )
    logfile = tmp_path / "publish.log"
    fd = os.open(toolkit, os.O_DIRECTORY)
    try:
        with (
            logfile.open("w") as log,
            subprocess.Popen(
                [toolkit / ".mise/tasks/repo/update"], env=env, stdout=log, stderr=log
            ) as proc,
        ):
            try:
                await_file(res / "held", proc, logfile)
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                (res / "release").touch()
            assert proc.wait(60) == 0, logfile.read_text()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    "failure,later",
    [
        ("repo-add", ("repo-remove", "paccache", "pacman-conf")),
        ("repo-remove", ("paccache", "pacman-conf")),
        ("paccache", ("pacman-conf",)),
        ("pacman-conf", ("sudo",)),
    ],
)
def test_maintenance_stops_at_failed_stage(tmp_path, failure, later):
    res = tmp_path / "resources"
    resource(res)
    (res / "recipes/different/.SRCINFO").write_text("pkgname = renamed\n")
    checkout = tmp_path / "consumer"
    consumer(checkout, ROOT, res, "domain")
    env = environment(tmp_path)
    command = tmp_path / "bin" / failure
    command.unlink()
    command.write_text(
        '#!/bin/sh\n[ "$1" != --help ] || exit 0\ntouch "$FIXTURE/failed"\nexit 42\n'
    )
    command.chmod(0o755)
    result = invoke(checkout, env, "repo:maintain")
    assert result.returncode != 0 and (res / "failed").is_file(), result.stderr
    if failure == "repo-add":
        assert result.returncode == 42
    assert not set(later).intersection(row[0] for row in calls(res))
