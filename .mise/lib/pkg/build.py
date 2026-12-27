# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Execute a completed planner result while the task lock and environment lease are held."""

import os
import signal
import subprocess
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))
from chroot import enable_repo, temporary
from pkg.planner_cli import Diagnostic, completed_plan, preview
from pkg.refresh import refresh
from repo import host
from repo.publication import publish_build


def validate(recipe):
    if not (recipe / "PKGBUILD").is_file():
        raise ValueError(f"PKGBUILD not found: {recipe}/PKGBUILD")


def build_recipe(recipe, directory, database):
    with temporary(marker=True) as marker:
        validate(recipe)
        args = [
            "makechrootpkg",
            "-r",
            os.environ["CHROOT_DIR"],
            "-c",
            "-u",
            "-x",
            "failure",
        ]
        base = os.environ.get("REPO_BASE", "")
        if os.path.isdir(base):
            args.extend(["-D", base])
        print(f"==> Building: {recipe}", file=sys.stderr)
        env = {**os.environ, "PKGDEST": str(directory), "LOGDEST": str(recipe / "logs")}
        subprocess.run(["mkdir", "-p", env["LOGDEST"]], cwd=recipe, check=True)
        status = subprocess.run(
            [*args, "--", "--cleanbuild"], cwd=recipe, env=env, check=False
        ).returncode
        if status:
            raise ValueError(
                f"makechrootpkg failed for: {recipe.name} (exit {status if status > 0 else 128 - status})"
            )
        return publish_build(directory, database, recipe, marker)


def execute(paths):
    if len(set(paths)) != len(paths):
        raise ValueError("duplicate recipe in package plan")
    recipes = tuple(map(Path, paths))
    for recipe in recipes:
        validate(recipe)
    if not recipes:
        print("No packages need building.")
        return 0
    for task in ("repo:create", "chroot:create"):
        status = subprocess.run(["mise", "run", task], check=False).returncode
        if status:
            return status if status > 0 else 128 - status
    if enable_repo():
        raise ValueError("unable to configure the build chroot repository")
    directory, db = Path(os.environ["REPO_DIR"]), os.environ["REPO_DB"]
    for recipe in recipes:
        if build_recipe(recipe, directory, db):
            return 1
        if enable_repo():
            raise ValueError("unable to refresh the build chroot repository")
    if host.main("refresh-sync"):
        raise ValueError(
            "packages were published, but the host sync database refresh failed"
        )
    return 0


def interrupt(signum, _frame):
    raise SystemExit(128 + signum)


def main(task, force, entries):
    try:
        plan = completed_plan(force, entries, refresh if task == "build" else None)
        if isinstance(plan, Diagnostic):
            print(plan.message, file=sys.stderr)
            return plan.status
        return preview(plan) if task == "plan" else execute(plan)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    raise SystemExit(main(sys.argv[1], sys.argv[2], sys.argv[3:]))
