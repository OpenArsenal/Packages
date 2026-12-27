# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A separate mise consumer with a private chroot and repository."""

import json
import os
import shutil

from native_fixture import ROOT, link_commands
from repo_fixture import archive
from workflow_fixture import stub_build_metadata


def include_tasks(directory, toolkit=ROOT):
    (directory / "mise.toml").write_text(
        '[vars]\npackaging_state_lock="fixture-lock"\n[task_config]\nincludes=['
        + json.dumps(str(toolkit / ".mise/tasks"))
        + "]\n"
    )


def prepare(task, case, dest, toolkit=ROOT):
    assert os.geteuid() != 0, "run native fixtures as an unprivileged user"
    resource = dest / "resource"
    repo = resource / "repo"
    chroot = resource / "build root"
    tmp = resource / "tmp"
    tmp.mkdir(parents=True)
    commands = dest / "bin"
    commands.mkdir()
    stub_build_metadata(commands)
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
    link_commands(
        commands,
        "build",
        (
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
        ),
    )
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
    include_tasks(resource, toolkit)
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
