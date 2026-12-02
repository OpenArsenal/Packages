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


def consumer(cwd, toolkit, resource, lock):
    cwd.mkdir()
    (cwd / "mise.toml").write_text(
        "[settings.task]\nrun_auto_install=false\n[task_config]\nincludes=["
        + json.dumps(str(toolkit / ".mise/tasks"))
        + "]\n[vars]\npackaging_state_lock="
        + json.dumps(lock)
        + "\n[env]\n"
        + "\n".join(
            f"{k} = {json.dumps(str(v))}"
            for k, v in {
                "REPO_NAME": "custom",
                "REPO_DIR": resource / "repo",
                "REPO_DB": resource / "repo/custom.db",
                "PACKAGES_DIR": resource / "recipes",
                "FIXTURE": resource,
                "CASE": "lock",
            }.items()
        )
        + "\n"
    )


def resource(path):
    (path / "repo").mkdir(parents=True)
    (path / "host/sync").mkdir(parents=True)
    (path / "repo/kept-1-1-any.pkg.tar.zst").touch()
    archive(
        path / "repo/custom.db",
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
    (recipe / ".SRCINFO").write_text("pkgname = kept\n")


def environment(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    for cmd in ("pacman", "repo-add", "repo-remove", "paccache", "pacman-conf", "sudo"):
        (commands / cmd).symlink_to(REFERENCE / "mock-native")
    return {
        **os.environ,
        "MISE_OFFLINE": "true",
        "MISE_TASK_RUN_AUTO_INSTALL": "false",
        "MISE_TRUSTED_CONFIG_PATHS": str(tmp_path),
        "MISE_STATE_DIR": str(tmp_path / "state"),
        "MISE_CACHE_DIR": str(tmp_path / "cache"),
        "MISE_CONFIG_DIR": str(tmp_path / "config"),
        "PATH": f"{commands}:/usr/bin",
        "PYTHONPATH": str(tmp_path / "foreign"),
        "LC_ALL": "C",
    }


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
        result = subprocess.run(
            ["mise", "run", "--skip-tools", "repo:maintain"],
            cwd=checkout,
            env=env,
            capture_output=True,
            check=False,
            timeout=60,
        )
        diagnostic = {
            "missing": b"missing .venv",
            "busy": b"environment busy",
            "stale": b"dependency configuration changed",
            "incompatible": b"native ABI fingerprint changed",
        }[fault]
        assert result.returncode != 0 and diagnostic in result.stderr, result.stderr
        assert not (res / "calls").exists()
    finally:
        os.close(fd)


def await_file(path, process, log):
    deadline = time.monotonic() + 60
    while not path.exists():
        assert process.poll() is None and time.monotonic() < deadline, log.read_text()
        time.sleep(0.05)


def test_nested_lock_through_final_sync(tmp_path):
    env = environment(tmp_path)
    shared, other = tmp_path / "shared", tmp_path / "other"
    resource(shared)
    resource(other)
    alias = tmp_path / "resource alias"
    alias.symlink_to(shared)
    owner, waiter, free = (tmp_path / n for n in ("owner", "waiter", "free"))
    consumer(owner, ROOT, shared, "shared-domain")
    consumer(waiter, ROOT, alias, "shared-domain")
    consumer(free, ROOT, other, "other-domain")
    # Pause at the final host sync. Previous child tasks have already exited.
    pacman = tmp_path / "bin/pacman"
    pacman.unlink()
    original = tmp_path / "original"
    original.mkdir()
    (original / "pacman").symlink_to(REFERENCE / "mock-native")
    pacman.write_text(
        '#!/bin/sh\nif [ "$1" = -Sy ]; then\n touch "$FIXTURE/held"\n'
        ' for i in $(seq 1 1200); do [ ! -e "$FIXTURE/release" ] || break; sleep .05; done\n'
        'fi\nexec "' + str(original / "pacman") + '" "$@"\n'
    )
    pacman.chmod(0o755)
    args = ["mise", "run", "--skip-tools"]
    logfile = tmp_path / "runner.log"
    with (
        logfile.open("w") as stream,
        subprocess.Popen(
            [*args, "repo:maintain"], cwd=owner, env=env, stdout=stream, stderr=stream
        ) as first,
    ):
        try:
            await_file(shared / "held", first, logfile)
            with subprocess.Popen(
                [*args, "repo:prune", "--dry-run"],
                cwd=waiter,
                env=env,
                stdout=stream,
                stderr=stream,
            ) as second:
                try:
                    before = (shared / "calls").read_bytes()
                    result = subprocess.run(
                        [*args, "repo:prune", "--dry-run"],
                        cwd=free,
                        env=env,
                        capture_output=True,
                        check=False,
                        timeout=60,
                    )
                    assert result.returncode == 0, result.stderr
                    assert (
                        second.poll() is None
                        and (shared / "calls").read_bytes() == before
                    )
                finally:
                    (shared / "release").touch()
                assert second.wait(60) == 0, logfile.read_text()
        finally:
            (shared / "release").touch()
        assert first.wait(60) == 0, logfile.read_text()
    assert json.loads((shared / "calls").read_text().splitlines()[-1])[0] == "paccache"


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
    result = subprocess.run(
        ["mise", "run", "--skip-tools", "repo:maintain"],
        cwd=checkout,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode != 0 and (res / "failed").is_file(), result.stderr
    calls = [json.loads(line)[0] for line in (res / "calls").read_text().splitlines()]
    assert not set(later).intersection(calls)
