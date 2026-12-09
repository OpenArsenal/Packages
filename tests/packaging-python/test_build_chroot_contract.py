# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run both sides through mise in an unprivileged, private consumer checkout."""

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest
from test_repo_contract import batched_archive_calls
from test_repo_records import archive

ROOT = Path(__file__).resolve().parents[2]
REF = ROOT / "tests/fixtures/phase8-build-chroot"
CASES = {
    "pkg:plan": ["explicit", "file", "invalid", "empty-file", "no-work", "force"],
    "pkg:build": [
        "explicit",
        "cwd",
        "invalid",
        "no-work",
        "force",
        "missing-split",
        "after-publish",
    ],
    "pkg:build-selected": [
        "file",
        "invalid-last",
        "bad-file",
        "empty-file",
        "no-work",
        "force",
    ],
    "chroot:create": ["create", "denied", "mount-error", "nosuid"],
    "chroot:update": ["update"],
    "chroot:destroy": [
        "decline",
        "enter",
        "confirmed",
        "overlap",
        "symlink",
        "mounted",
        "mount-error",
    ],
}


def unpack(dest):
    with tarfile.open(REF / "source.tar.gz") as source:
        source.extractall(dest, filter="data")
    for row in (REF / "blobs").read_text().splitlines():
        mode, _, oid, name = row.split()
        path = dest / name
        data = path.read_bytes()
        assert hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == oid
        assert bool(path.stat().st_mode & 0o100) == (mode == "100755")
    shutil.copytree(ROOT / ".venv", dest / ".venv", symlinks=True)
    return dest


@pytest.fixture(scope="session", params=["reference", "current"])
def toolkit(request, tmp_path_factory):
    if request.param == "reference":
        return unpack(tmp_path_factory.mktemp("phase8"))
    return ROOT


def snapshot(resource):
    files = {}
    for path in sorted(resource.rglob("*")):
        if path.is_symlink():
            value = os.readlink(path)
        elif path.is_dir():
            value = "/"
        elif path == resource / "repo/local.db":
            with tarfile.open(path) as database:
                value = [database.extractfile(m).read().decode() for m in database]
        else:
            value = path.read_text()
        files[str(path.relative_to(resource))] = [
            stat.S_IMODE(path.lstat().st_mode),
            value,
        ]
    return files


def prepare(task, case, dest, toolkit):
    assert os.geteuid() != 0, "run native fixtures as an unprivileged user"
    resource = dest / "resource"
    repo = resource / "repo"
    chroot = resource / "build root"
    tmp = resource / "tmp"
    tmp.mkdir(parents=True)
    commands = dest / "bin"
    commands.mkdir()
    for name in (
        "bash",
        "sh",
        "awk",
        "sed",
        "env",
        "realpath",
        "flock",
        "dirname",
        "mktemp",
    ):
        (commands / name).symlink_to(shutil.which(name))
    for name in (
        "sort",
        "mise",
        "sudo",
        "mkdir",
        "rm",
        "install",
        "id",
        "pacman",
        "pacman-conf",
        "repo-add",
        "findmnt",
        "mkarchroot",
        "arch-nspawn",
        "makechrootpkg",
        "bsdtar",
    ):
        (commands / name).symlink_to(REF / "mock-native")
    consumer = resource / "recipes/client space"
    for directory, info in (
        (consumer, "depends = dep\npkgname = consumer"),
        (consumer.parent / "library", "pkgname = dep\npkgname = dep-doc"),
    ):
        directory.mkdir(parents=True)
        (directory / "PKGBUILD").touch()
        (directory / ".SRCINFO").write_text(
            f"pkgbase = {directory.name}\npkgver = 1\npkgrel = 1\n{info}\n"
        )
    selection = resource / "requested"
    selection.write_bytes(b"  client space  # selected\r\n")
    if case == "empty-file":
        selection.write_text("# nothing\n")
    if case == "invalid-last":
        selection.write_text("client space\nunknown\n")
    if case == "bad-file":
        selection.unlink()
        selection.mkdir()
    if case in ("force", "no-work", "missing-split"):
        repo.mkdir()
        if case != "missing-split":
            archive(
                repo / "local.db",
                [("consumer/desc", b"%NAME%\nconsumer\n\n%VERSION%\n1-1\n")],
            )
        else:
            old = repo / "dep-doc-0-1-any.pkg.tar.gz"
            old.write_text("dep-doc")
            os.utime(old, (1, 1))
    (resource / "host/sync").mkdir(parents=True)
    (resource / "host/sync/local.db").write_text("cached")
    (resource / "custom.conf").write_text("[options]\nInclude = fixture\n")
    if task == "chroot:destroy":
        chroot.mkdir()
        (chroot / "sentinel").touch()
    if case == "symlink":
        (resource / "alias").symlink_to(chroot)
    (resource / "mise.toml").write_text(
        '[vars]\npackaging_state_lock="fixture-lock"\n[task_config]\nincludes=['
        + json.dumps(str(toolkit / ".mise/tasks"))
        + "]\n"
    )
    env = {
        "PATH": str(commands),
        "HOME": str(dest / "home"),
        "LC_ALL": "C",
        "TMPDIR": str(tmp),
        "MISE_TRUSTED_CONFIG_PATHS": str(resource),
        "MISE_OFFLINE": "true",
        "MISE_QUIET": "true",
        "MISE_TASK_RUN_AUTO_INSTALL": "false",
        "MISE_COLOR": "false",
        "FIXTURE_MISE": shutil.which("mise"),
        "RESOURCE": str(resource),
        "CASE": case,
        "REPO_BASE": str(resource),
        "REPO_DIR": str(chroot / "archives" if case == "overlap" else repo),
        "REPO_NAME": "local",
        "REPO_DB": str(repo / "local.db"),
        "REPO_SIG_LEVEL": "Required TrustedOnly",
        "PACKAGES_DIR": str(consumer.parent),
        "PACKAGES_FILE": str(selection),
        "CHROOT_BASE": str(resource),
        "CHROOT_DIR": str(resource / "alias" if case == "symlink" else chroot),
        "CHROOT_PACMAN_CONF": str(resource / "custom.conf"),
    }
    args = ["mise", "run", "--raw", "--skip-tools"]
    if task == "chroot:destroy" and case not in ("decline", "enter"):
        args.append("--yes")
    args.append(task)
    if case == "force":
        args.append("--force")
    if task in ("pkg:build", "pkg:plan") and case not in ("cwd", "file", "empty-file"):
        args.append("unknown" if case == "invalid" else str(consumer))
    return args, env, consumer


def observe(task, case, dest, toolkit):
    args, env, consumer = prepare(task, case, dest, toolkit)
    resource = Path(env["RESOURCE"])
    before = snapshot(resource)
    command = [env["FIXTURE_MISE"], *args[1:]]
    if case == "enter":
        # util-linux script supplies the controlling terminal used by mise.
        command = ["/usr/bin/script", "-qec", shlex.join(command), "/dev/null"]
        env["TERM"] = "dumb"
        env["SHELL"] = "/usr/bin/sh"
    result = subprocess.run(
        command,
        cwd=consumer,
        env=env,
        input=b"\n",
        capture_output=True,
        check=False,
        timeout=30,
        umask=0o022,
    )
    after = snapshot(resource)
    calls = dest / "calls"
    record = {
        "argv": args,
        "cwd": str(consumer),
        "stdout": os.fsdecode(result.stdout),
        "stderr": os.fsdecode(result.stderr),
        "status": result.returncode,
        "calls": [json.loads(line) for line in calls.read_text().splitlines()]
        if calls.exists()
        else [],
        "changes": {
            k: after.get(k)
            for k in sorted(before.keys() | after.keys())
            if before.get(k) != after.get(k)
        },
    }
    normalized = (
        json.dumps(record)
        .replace(str(dest), "<fixture>")
        .replace(str(toolkit), "<toolkit>")
    )
    return json.loads(
        re.sub(r"(/resource/tmp/)tmp\.[a-zA-Z0-9]+", r"\1<temp>", normalized)
    )


@pytest.mark.parametrize("task,case", [(t, c) for t in CASES for c in CASES[t]])
def test_task_contract(task, case, tmp_path, toolkit):
    actual = observe(task, case, tmp_path, toolkit)
    expected = json.loads((REF / "observations.json").read_text())[f"{task}/{case}"]
    if toolkit == ROOT and task in ("pkg:build", "pkg:build-selected"):
        expected["calls"] = batched_archive_calls(expected["calls"])
    if toolkit == ROOT and task == "chroot:destroy":
        # The frozen shell task combined two mutually exclusive output formats.
        for call in expected["calls"]:
            if call[0] == "findmnt":
                call.remove("--list")
    assert actual == expected


def test_confirmed_destroy_with_native_findmnt(tmp_path):
    args, env, cwd = prepare("chroot:destroy", "confirmed", tmp_path, ROOT)
    findmnt = tmp_path / "bin/findmnt"
    findmnt.unlink()
    findmnt.symlink_to("/usr/bin/findmnt")
    result = subprocess.run(
        [env["FIXTURE_MISE"], *args[1:]],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not Path(env["CHROOT_DIR"]).exists()


def metadata(toolkit, dest):
    config = dest / "mise.toml"
    config.write_text(
        '[vars]\npackaging_state_lock="fixture-lock"\n[task_config]\nincludes=['
        + json.dumps(str(toolkit / ".mise/tasks"))
        + "]\n"
    )
    cwd = dest / "recipe"
    cwd.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(dest / "home"),
        "MISE_OFFLINE": "true",
        "MISE_TRUSTED_CONFIG_PATHS": str(dest),
        "LC_ALL": "C",
    }
    rows = {}
    for task in CASES:
        info = json.loads(
            subprocess.check_output(
                ["mise", "tasks", "info", "-J", task], cwd=cwd, env=env
            )
        )
        row = {
            key: info[key]
            for key in (
                "name",
                "description",
                "aliases",
                "depends",
                "hide",
                "lock",
                "usage_spec",
            )
        }
        row["dir"] = os.path.relpath(info["dir"], dest)
        row["source"] = str(Path(info["source"]).relative_to(toolkit))
        # mise tasks info omits confirmation. Read the mise directive itself.
        row["confirm"] = next(
            (
                line.partition("confirm=")[2]
                for line in Path(info["source"]).read_text().splitlines()
                if re.match(r"^#\s*MISE\s+confirm=", line)
            ),
            None,
        )
        rows[task] = row
    return rows


def test_task_metadata(tmp_path, toolkit):
    assert metadata(toolkit, tmp_path) == json.loads(
        (REF / "task-contract.json").read_text()
    )
