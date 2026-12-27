# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real mise tasks in an unprivileged consumer checkout."""

import json
import os
import re
import shlex
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest
from build_fixture import include_tasks, prepare
from native_fixture import ROOT, calls, install_repo, invoke, sync_files, tree


def test_confirmed_destroy_with_native_findmnt(tmp_path):
    args, env, cwd = prepare("chroot:destroy", "confirmed", tmp_path)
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


BASE_CONF = b"[options]\nArchitecture = x86_64\n[fixture-core]\n"
PROMPT = "Delete the configured build chroot?"


def run(tmp_path, task, case):
    args, env, consumer = prepare(task, case, tmp_path)
    root = tmp_path / "resource"
    assert consumer == root / "recipes/client space"
    expected = tree(root)
    command = [env["FIXTURE_MISE"], *args[1:]]
    if case == "enter":
        command = ["/usr/bin/script", "-qec", shlex.join(command), "/dev/null"]
        env.update(TERM="dumb", SHELL="/usr/bin/sh")
    result = invoke(command, consumer, env)
    # Check the scratch directory and name format, ignoring only the random suffix.
    temp = re.compile(re.escape(str(root / "tmp")) + r"/tmp\.[a-zA-Z0-9]+")
    log = [
        ["<temp>" if temp.fullmatch(arg) else arg for arg in call]
        for call in calls(tmp_path)
    ]
    return result, log, expected


def at(cwd, name, *args):
    return [name, str(cwd), *map(str, args)]


def privileged(cwd, *args):
    return [at(cwd, "sudo", *args), at(cwd, *args)]


def config_install(root, cwd):
    conf = root / "build root/root/etc/pacman.conf"
    return [
        *privileged(cwd, "install", "-m", "0644", "<temp>", conf),
        at(cwd, "rm", "-f", "<temp>"),
    ]


def mount_options(root):
    return at(root, "findmnt", "--noheadings", "--output", "OPTIONS", "--target", root)


def provision(root):
    chroot = root / "build root"
    return [
        mount_options(root),
        *privileged(root, "mkdir", "-p", "--", chroot),
        at(root, "pacman-conf", "--config", root / "custom.conf"),
        at(root, "pacman", "-Si", "cachyos-keyring"),
        *privileged(
            root,
            "mkarchroot",
            "-C",
            "<temp>",
            chroot / "root",
            "base-devel",
            "git",
            "archlinux-keyring",
            "cachyos-keyring",
        ),
        *config_install(root, root),
    ]


def expect_chroot(expected, root, *, enabled=False):
    chroot = root / "build root"
    for path in (chroot, chroot / "root", chroot / "root/etc"):
        expected[path] = (0o755, None)
    config = BASE_CONF
    if enabled:
        config += f"\n[local]\nSigLevel = Required TrustedOnly\nServer = file://{root}/repo\n".encode()
    expected[chroot / "root/etc/pacman.conf"] = (0o644, config)


@pytest.mark.parametrize("task", ["chroot:create", "chroot:update"])
def test_chroot_provisioning(tmp_path, task):
    root = tmp_path / "resource"
    result, log, expected = run(tmp_path, task, task.split(":")[1])
    assert result.returncode == 0, result.stderr
    assert not result.stdout and not result.stderr
    commands = provision(root)
    if task == "chroot:update":
        commands += privileged(
            root,
            "arch-nspawn",
            root / "build root/root",
            "pacman",
            "-Syu",
            "--noconfirm",
        )
    assert log == commands
    expect_chroot(expected, root)
    assert tree(root) == expected


@pytest.mark.parametrize("case", ["denied", "mount-error", "nosuid"])
def test_provisioning_refusal(tmp_path, case):
    root = tmp_path / "resource"
    result, log, before = run(tmp_path, "chroot:create", case)
    assert result.returncode == 1 and not result.stdout
    message = {
        "denied": "sudo: fixture authorization denied",
        "mount-error": f"error: unable to inspect chroot mount options: {root}",
        "nosuid": (
            f"error: chroot filesystem is mounted nosuid: {root}/build root\n"
            "       set CHROOT_BASE to a filesystem that permits setuid binaries"
        ),
    }[case]
    assert result.stderr == f"{message}\n[chroot:create] ERROR task failed\n"
    assert log == provision(root)[: 2 if case == "denied" else 1]
    assert tree(root) == before


@pytest.mark.parametrize(
    "case",
    ["decline", "enter", "confirmed", "overlap", "symlink", "mounted", "mount-error"],
)
def test_destroy(tmp_path, case):
    root = tmp_path / "resource"
    chroot = root / "build root"
    result, log, expected = run(tmp_path, "chroot:destroy", case)
    mounts = at(root, "findmnt", "--raw", "--noheadings", "--output", "TARGET")
    if case == "confirmed":
        assert result.returncode == 0 and not result.stdout and not result.stderr
        assert log == [
            mounts,
            *privileged(root, "rm", "-rf", "--one-file-system", "--", chroot),
        ]
        del expected[chroot], expected[chroot / "sentinel"]
    elif case == "enter":
        assert result.returncode == 1 and not result.stderr and not log
        # Ignore terminal colors and cursor movement, but check the selected answer.
        output = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", result.stdout)
        assert f"{PROMPT} No" in output
        assert "[chroot:destroy] ERROR aborted by user" in output
        assert "[chroot:destroy] ERROR task failed" in output
    else:
        assert result.returncode == 1 and not result.stdout
        message = {
            "decline": "[chroot:destroy] ERROR task requires confirmation but there was nobody to ask; pass --yes to accept",
            "overlap": f"error: chroot overlaps published repository data: {chroot}/archives",
            "symlink": f"error: refusing unsafe CHROOT_DIR: {root}/alias",
            "mounted": f"error: refusing to delete chroot containing a mount: {chroot}/mounted dir",
            "mount-error": f"error: unable to inspect mounts before deleting: {chroot}",
        }[case]
        assert result.stderr == f"{message}\n[chroot:destroy] ERROR task failed\n"
        assert log == ([mounts] if case in ("mounted", "mount-error") else [])
    assert tree(root) == expected


def read_db(root, cwd):
    return at(cwd, "bsdtar", "-cf", "-", "--format=pax", f"@{root}/repo/local.db")


def inspect_host(cwd):
    return [
        at(cwd, "pacman-conf", flag)
        for flag in ("RootDir", "DBPath", "Architecture", "--repo-list", "SigLevel")
    ]


@pytest.mark.parametrize(
    "task,case",
    [
        ("pkg:plan", "invalid"),
        ("pkg:plan", "empty-file"),
        ("pkg:build", "invalid"),
        ("pkg:build-selected", "invalid-last"),
        ("pkg:build-selected", "bad-file"),
        ("pkg:build-selected", "empty-file"),
    ],
)
def test_invalid_selection_stops_before_setup(tmp_path, task, case):
    root = tmp_path / "resource"
    result, log, before = run(tmp_path, task, case)
    if case == "bad-file":
        message = f"error: invalid package selection file: {root}/requested"
    elif case == "empty-file":
        message = (
            "No packages requested."
            if task == "pkg:plan"
            else f"No packages listed in {root}/requested"
        )
    else:
        message = "error: no local package provides: unknown"
    assert result.returncode == 1 and not result.stdout
    assert result.stderr == f"{message}\n[{task}] ERROR task failed\n"
    assert not log
    assert tree(root) == before


@pytest.mark.parametrize("task", ["pkg:plan", "pkg:build", "pkg:build-selected"])
def test_already_published(tmp_path, task):
    root = tmp_path / "resource"
    result, log, before = run(tmp_path, task, "no-work")
    assert result.returncode == 0 and not result.stderr
    assert result.stdout == (
        "" if task == "pkg:plan" else "No packages need building.\n"
    )
    cwd = root if task == "pkg:build-selected" else root / "recipes/client space"
    assert log == [read_db(root, cwd)]
    assert tree(root) == before


@pytest.mark.parametrize("case", ["explicit", "file", "force"])
def test_plan_is_read_only(tmp_path, case):
    root = tmp_path / "resource"
    consumer = root / "recipes/client space"
    result, log, before = run(tmp_path, "pkg:plan", case)
    assert result.returncode == 0 and not result.stderr
    assert (
        result.stdout == f"library\t{root}/recipes/library\nclient space\t{consumer}\n"
    )
    reads = [read_db(root, consumer)] if case == "force" else []
    assert log == reads + inspect_host(consumer)
    assert tree(root) == before


def build_commands(root, cwd, recipe, outputs, *, indexed, missing=False):
    repo = root / "repo"
    paths = [repo / f"{name}-1-1-any.pkg.tar.gz" for name in outputs]
    if missing:
        paths.append(repo / "dep-doc-0-1-any.pkg.tar.gz")
    commands = [
        at(recipe, "mkdir", "-p", recipe / "logs"),
        at(
            recipe,
            "makechrootpkg",
            "-r",
            root / "build root",
            "-c",
            "-u",
            "-x",
            "failure",
            "-D",
            root,
            "--",
            "--cleanbuild",
        ),
        at(repo, "pacman", "-Qp", "--", *paths),
    ]
    if not missing:
        if indexed:
            commands.append(read_db(root, cwd))
        commands += [
            at(cwd, "repo-add", "--help"),
            at(cwd, "repo-add", "--wait-for-lock", repo / "local.db", *paths),
        ]
    commands.append(at(cwd, "rm", "-f", "--", "<temp>"))
    return commands


def check_publication(root, expected, names, *, force=False):
    repo = root / "repo"
    db = repo / "local.db"
    records = []
    if force:
        records.append(("consumer/desc", b"%NAME%\nconsumer\n\n%VERSION%\n1-1\n"))
    for name in names:
        path = repo / f"{name}-1-1-any.pkg.tar.gz"
        expected[path] = (0o644, name.encode())
        data = f"%NAME%\n{name}\n\n%VERSION%\n1-1\n\n%FILENAME%\n{path.name}\n".encode()
        records.append((f"{name}/desc", data))
    # Check the ordered tar members independently of timestamps and compression.
    with tarfile.open(db) as stream:
        assert [(m.name, stream.extractfile(m).read()) for m in stream] == records
    actual = tree(root)
    assert actual.pop(db)[0] == 0o644
    expected.pop(db, None)
    assert actual == expected


def setup_commands(root, cwd, *, force=False, create=True):
    commands = [read_db(root, cwd)] if force else []
    commands += inspect_host(cwd)
    commands.append(at(cwd, "mise", "run", "repo:create"))
    if create:
        commands += install_repo(root, root / "repo")
    commands.append(at(cwd, "mise", "run", "chroot:create"))
    commands += provision(root)
    if force:
        commands += config_install(root, cwd)
    return commands


@pytest.mark.parametrize(
    "task,case",
    [
        ("pkg:build", "explicit"),
        ("pkg:build", "cwd"),
        ("pkg:build", "force"),
        ("pkg:build-selected", "file"),
        ("pkg:build-selected", "force"),
    ],
)
def test_publish_dependencies_before_consumer(tmp_path, task, case):
    root = tmp_path / "resource"
    library = root / "recipes/library"
    consumer = root / "recipes/client space"
    cwd = root if task == "pkg:build-selected" else consumer
    force = case == "force"
    result, log, expected = run(tmp_path, task, case)
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "" if force else f"Creating repository directory: {root}/repo\n"
    )
    assert result.stderr == (
        f"==> Building: {library}\n==> Publishing: dep\n==> Publishing: dep-doc\n"
        f"==> Building: {consumer}\n==> Publishing: consumer\n"
    )
    commands = setup_commands(root, cwd, force=force, create=not force)
    commands += build_commands(root, cwd, library, ["dep", "dep-doc"], indexed=force)
    if not force:
        commands += config_install(root, cwd)
        expected[root / "repo"] = (0o775, None)
    commands += build_commands(root, cwd, consumer, ["consumer"], indexed=True)
    commands.append(at(cwd, "pacman-conf", "DBPath"))
    commands += privileged(
        cwd, "rm", "-f", "--", *sync_files(root / "host/sync", "local")
    )
    commands += privileged(cwd, "pacman", "-Sy", "--noconfirm")
    assert log == commands
    expect_chroot(expected, root, enabled=True)
    del expected[root / "host/sync/local.db"]
    for recipe in (library, consumer):
        expected[recipe / "logs"] = (0o755, None)
    check_publication(root, expected, ["dep", "dep-doc", "consumer"], force=force)


@pytest.mark.parametrize("case", ["missing-split", "after-publish"])
def test_failed_dependency_stops_before_consumer_and_host_sync(tmp_path, case):
    root = tmp_path / "resource"
    library = root / "recipes/library"
    cwd = root / "recipes/client space"
    result, log, expected = run(tmp_path, "pkg:build", case)
    assert result.returncode == 1
    missing = case == "missing-split"
    commands = setup_commands(root, cwd, create=not missing)
    outputs = ["dep"] if missing else ["dep", "dep-doc"]
    commands += build_commands(
        root, cwd, library, outputs, indexed=False, missing=missing
    )
    expect_chroot(expected, root)
    expected[library / "logs"] = (0o755, None)
    if missing:
        assert not result.stdout
        error = "error: build completed but no new archive found for: dep-doc"
        expected[root / "repo/dep-1-1-any.pkg.tar.gz"] = (0o644, b"dep")
        assert tree(root) == expected
    else:
        assert result.stdout == f"Creating repository directory: {root}/repo\n"
        error = "==> Publishing: dep-doc\nerror: unable to refresh the build chroot repository"
        commands += config_install(root, cwd)
        expected[root / "repo"] = (0o775, None)
        check_publication(root, expected, outputs)
    assert (
        result.stderr
        == f"==> Building: {library}\n==> Publishing: dep\n{error}\n[pkg:build] ERROR task failed\n"
    )
    assert log == commands


@pytest.mark.parametrize(
    "task,description",
    [
        ("pkg:plan", "Show the local package build order without building"),
        ("pkg:build", "Build one package and its local dependencies"),
        (
            "pkg:build-selected",
            "Build packages from PACKAGES_FILE and their local dependencies",
        ),
        ("chroot:create", "Provision the clean package-build chroot"),
        ("chroot:update", "Update the pristine package-build chroot"),
        ("chroot:destroy", "Destroy the clean package-build chroot"),
    ],
)
def test_task_metadata(tmp_path, task, description):
    include_tasks(tmp_path)
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "MISE_OFFLINE": "true",
        "MISE_TRUSTED_CONFIG_PATHS": str(tmp_path),
        "LC_ALL": "C",
    }
    info = json.loads(
        subprocess.check_output(
            ["mise", "tasks", "info", "-J", task], cwd=recipe, env=env
        )
    )
    source = ROOT / ".mise/tasks" / task.replace(":", "/")
    assert Path(info["source"]) == source
    assert info["name"] == task and info["description"] == description
    assert info["lock"] == ["fixture-lock"]
    assert info["aliases"] == []
    assert info["depends"] == (["chroot:create"] if task == "chroot:update" else [])
    assert info["hide"] is (task in ("chroot:create", "chroot:destroy"))
    accepts_package = task in ("pkg:plan", "pkg:build")
    assert Path(info["dir"]) == (recipe if accepts_package else tmp_path)
    # mise tasks info omits the confirmation policy.
    confirms = [
        tomllib.loads(line.removeprefix("# MISE "))["confirm"]
        for line in source.read_text().splitlines()
        if line.startswith("# MISE confirm=")
    ]
    assert confirms == (
        [{"message": PROMPT, "default": "no"}] if task == "chroot:destroy" else []
    )

    spec = info["usage_spec"]
    cmd = spec["cmd"]
    assert spec["bin"] == spec["name"] == cmd["name"] == task
    assert cmd["help"] == description
    assert not cmd["subcommands"] and not cmd["aliases"] and not cmd["hidden_aliases"]
    assert cmd["unknown_flags"] is None and spec["unknown_flags"] is None
    assert cmd["args_override_self"] and not cmd["hide"]
    assert not cmd["full_cmd"] and not cmd["headings"] and not cmd["examples"]
    assert not cmd["mounts"] and not any(spec["config"].values())
    assert spec.get("about") == (description if task.startswith("pkg:") else None)
    assert not spec["complete"] and not spec["usage"]
    flags = {}
    if task.startswith("pkg:"):
        flags["force"] = {
            "pkg:build": "Rebuild the selected package even if the same version is already published",
            "pkg:plan": "Plan explicitly selected packages even if the same version is already published",
            "pkg:build-selected": "Rebuild explicitly selected packages even if the same version is already published",
        }[task]
    if task == "pkg:build":
        flags["refresh-checksums"] = (
            "Recalculate all source checksums for the selected recipe before planning"
        )
    assert [flag["name"] for flag in cmd["flags"]] == list(flags)
    for flag in cmd["flags"]:
        name = flag["name"]
        assert flag["long"] == [name] and flag["usage"] == f"--{name}"
        assert flag["help"] == flag["help_first_line"] == flags[name]
        assert not flag["short"] and not flag["hide"] and not flag["global"]
    usage = [f"[--{name}]" for name in flags]
    if accepts_package:
        usage.append("[package]")
        (arg,) = cmd["args"]
        assert arg["name"] == "package" and arg["usage"] == "[package]"
        assert (
            not arg["required"] and not arg["hide"] and arg["double_dash"] == "Optional"
        )
        assert (
            arg["help"]
            == arg["help_first_line"]
            == (
                "Package name or directory; omit to use PACKAGES_FILE"
                if task == "pkg:plan"
                else "Package name or directory; defaults to the invocation directory"
            )
        )
    else:
        assert not cmd["args"]
    assert cmd["usage"] == " ".join(usage)
