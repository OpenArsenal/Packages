#!/usr/bin/env -S -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 2 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5A contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Toolkit-owned Python environment. The bootstrap needs only the stdlib."""

from __future__ import annotations

import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import file_digest
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parents[2]
VENV = ROOT / ".venv"
PYTHON = VENV / "bin/python"
MANAGED = Path.home() / ".local/share/uv/python"
SYSTEM_ALPM = Path("/usr/lib/libalpm.so")
UV_TOOL = "aqua:astral-sh/uv"
LOADER_VARS = {"LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT"}

WORKERS = {
    "pkg:update": "pkg/update.py",
    "repo:clean": "repo/reconcile.py",
    "repo:prune": "repo/prune.py",
    "repo:update": "repo/publication.py",
}

HOST_TOOLS = (
    "arch-nspawn",
    "bash",
    "bsdtar",
    "curl",
    "findmnt",
    "git",
    "gpg",
    "makechrootpkg",
    "makepkg",
    "mkarchroot",
    "nvchecker",
    "paccache",
    "pacman",
    "pacman-conf",
    "pkgctl",
    "python3",
    "repo-add",
    "repo-remove",
    "timeout",
    "updpkgsums",
    "vercmp",
)


class EnvironmentProblem(RuntimeError):
    pass


class Binding(TypedDict):
    fingerprint: dict[str, str]
    dev: bool
    description: str


def clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in LOADER_VARS}


@contextmanager
def lease(*, exclusive: bool = False) -> Iterator[int]:
    # The directory inode is stable across .venv replacements and shared by
    # consumers with different MISE_STATE_DIR values. No lock file is needed.
    fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(
                fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
            )
        except BlockingIOError:
            raise EnvironmentProblem(
                "Python environment busy. Finish active toolkit tasks or provisioning before retrying."
            ) from None
        yield fd
    finally:
        # Closing, rather than unlocking, also protects a child that still
        # holds the same open file description after its parent was interrupted.
        os.close(fd)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def inputs() -> dict[str, str]:
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise EnvironmentProblem("native ABI incompatible: expected x86_64 Linux")
    try:
        library = SYSTEM_ALPM.resolve(strict=True)
    except FileNotFoundError as error:
        raise EnvironmentProblem(
            f"native ABI incompatible: missing {SYSTEM_ALPM}"
        ) from error
    if not re.fullmatch(r"libalpm\.so\.16(?:\.[0-9]+)*", library.name):
        raise EnvironmentProblem(
            f"native ABI incompatible: unqualified libalpm {library}"
        )
    return {
        "libalpm": str(library),
        "libalpm_sha256": digest(library),
        "lock_sha256": digest(ROOT / "uv.lock"),
        "project_sha256": digest(ROOT / "pyproject.toml"),
    }


def interpreter() -> Path:
    # Resolve symlinks before executing the venv, including uv's minor-version link.
    base = PYTHON.resolve(strict=True)
    if (
        not base.is_relative_to(MANAGED.resolve(strict=True))
        or not base.is_file()
        or not os.access(base, os.X_OK)
    ):
        raise EnvironmentProblem(
            "Expected uv-managed Python. Run mise run py:sync --rebuild."
        )
    return base


def binding() -> Binding:
    import pyalpm
    import toolz.curried

    if (
        Path(sys.prefix).resolve() != VENV
        or "include-system-site-packages = false"
        not in (VENV / "pyvenv.cfg").read_text().splitlines()
    ):
        raise EnvironmentProblem("expected an isolated toolkit virtual environment")
    extension = Path(pyalpm.__file__).resolve()
    if not extension.is_relative_to(VENV) or not Path(
        toolz.curried.__file__
    ).resolve().is_relative_to(VENV):
        raise EnvironmentProblem(
            "pyalpm and Toolz must come from the toolkit environment"
        )
    base = interpreter()
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    if (
        sys.implementation.name != "cpython"
        or project["project"]["requires-python"] != f"=={minor}.*"
        or Path(sys._base_executable).resolve(strict=True) != base
    ):
        raise EnvironmentProblem(f"unexpected Python interpreter: {base}")
    current = {
        **inputs(),
        "python": platform.python_version(),
        "abi": sysconfig.get_config_var("SOABI"),
        "executable": str(base),
        "python_sha256": digest(base),
    }
    loaded = {
        line.split(maxsplit=5)[-1]
        for line in Path("/proc/self/maps").read_text().splitlines()
        if re.search(r"/libalpm\.so\.", line)
    }
    if loaded != {current["libalpm"]} or pyalpm.vercmp("1:1.0-1", "2.0-1") <= 0:
        raise EnvironmentProblem(
            "native ABI incompatible: unexpected loaded libalpm or version comparison"
        )
    try:
        version("ruff")
    except PackageNotFoundError:
        dev = False
    else:
        dev = os.access(VENV / "bin/ruff", os.X_OK)
    return {
        "fingerprint": current,
        "dev": dev,
        "description": (
            f"Python {current['python']} ({current['abi']}) via {base}\n"
            f"pyalpm {pyalpm.version()} at {extension}\n"
            f"libalpm {current['libalpm']} (sha256 {current['libalpm_sha256']})"
        ),
    }


def probe(fd: int) -> Binding:
    result = subprocess.run(
        [PYTHON, "-IB", Path(__file__).resolve(), "binding"],
        env=clean_env(),
        capture_output=True,
        text=True,
        check=False,
        pass_fds=(fd,),
    )
    if result.returncode:
        detail = result.stderr.strip() or f"binding probe exited {result.returncode}"
        raise EnvironmentProblem(
            f"native ABI incompatible or damaged environment: {detail}"
        )
    return json.loads(result.stdout)


def readiness(fd: int, *, dev: bool = False, check_profile: bool = False) -> Binding:
    if VENV.is_symlink() or not VENV.is_dir():
        raise EnvironmentProblem(
            "Expected a real .venv directory. Run mise run py:sync."
        )
    stamp_path = VENV / ".toolkit-ready"
    try:
        if stamp_path.is_symlink() or not stamp_path.is_file():
            raise ValueError
        stamp = json.loads(stamp_path.read_text())
        if not isinstance(stamp, dict) or stamp.get("profile") not in (
            "runtime",
            "dev",
        ):
            raise ValueError
    except (OSError, ValueError) as error:
        raise EnvironmentProblem(
            "Invalid environment stamp. Inspect .venv or run mise run py:sync --rebuild."
        ) from error

    profile = stamp.pop("profile")
    if any(stamp.get(k) != v for k, v in inputs().items()):
        raise EnvironmentProblem(
            "Project, lockfile or libalpm changed. Run mise run py:sync --rebuild."
        )
    base = interpreter()
    if stamp.get("executable") != str(base) or stamp.get("python_sha256") != digest(
        base
    ):
        raise EnvironmentProblem(
            "Python interpreter changed. Run mise run py:sync --rebuild."
        )
    report = probe(fd)
    if report["fingerprint"] != stamp:
        raise EnvironmentProblem(
            "Python or native inputs changed. Run mise run py:sync --rebuild."
        )
    if (dev or (check_profile and profile == "dev")) and not report["dev"]:
        raise EnvironmentProblem("Missing Ruff. Run mise run py:sync --dev --rebuild.")
    return report


def pinned_uv() -> Path:
    result = subprocess.run(
        ["mise", "-C", ROOT, "which", "uv", "--tool", UV_TOOL],
        env=clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    path = Path(result.stdout.strip())
    if result.returncode or not path.is_absolute() or not os.access(path, os.X_OK):
        raise EnvironmentProblem(
            f"Install the pinned uv from the toolkit checkout with mise install {UV_TOOL}."
        )
    return path


def sync(fd: int, *, dev: bool, rebuild: bool) -> int:
    if os.path.lexists(ROOT / ".venv.setup"):
        raise EnvironmentProblem(
            "Legacy .venv.setup guard exists. Verify that no old setup is running before removing it."
        )
    exists = os.path.lexists(VENV)
    if exists and not rebuild:
        report = readiness(fd, dev=dev, check_profile=True)
        print(
            "Python environment already ready (development)."
            if report["dev"]
            else "Python environment already ready (runtime)."
        )
        return 0
    if VENV.is_symlink() or (exists and not VENV.is_dir()):
        raise EnvironmentProblem(
            "Refusing to rebuild a symlink or non-directory .venv. Inspect it manually."
        )

    before = inputs()
    uv = pinned_uv()
    if not os.access("/usr/bin/ninja", os.X_OK):
        raise EnvironmentProblem("Missing native prerequisite: distro ninja.")

    if exists:
        # A broken uv executable must leave the current environment in place.
        subprocess.run([uv, "--version"], env=clean_env(), check=True)
        backup = Path(tempfile.mkdtemp(dir=ROOT, prefix=".venv-backup."))
        VENV.rename(backup / ".venv")
        print(f"Previous Python environment saved at: {backup / '.venv'}", flush=True)
    print(
        f"Provisioning at {VENV}; inspect this path if setup is interrupted.",
        flush=True,
    )

    with tempfile.TemporaryDirectory(prefix="toolkit-uv-") as config:
        # Do not discover consumer/user uv settings, a compiler on PATH, or
        # wheels built before this native stack was available.
        result = subprocess.run(
            [
                uv,
                "sync",
                "--locked",
                "--no-cache",
                "--managed-python",
                *(["--group", "dev"] if dev else []),
            ],
            cwd=ROOT,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": os.environ["HOME"],
                "XDG_CONFIG_HOME": config,
                "UV_PROJECT_ENVIRONMENT": str(VENV),
                "UV_PYTHON_INSTALL_DIR": str(MANAGED),
            },
            check=False,
            pass_fds=(fd,),
        )
    if result.returncode:
        print(f"Python setup failed; inspect {VENV} before retrying.", file=sys.stderr)
        return result.returncode if result.returncode > 0 else 128 - result.returncode
    interpreter()
    report = probe(fd)
    if report["dev"] != dev:
        raise EnvironmentProblem(
            "Provisioned Python environment does not match the requested dependency group."
        )
    if before != inputs() or any(
        report["fingerprint"][key] != value for key, value in before.items()
    ):
        raise EnvironmentProblem("Python or native inputs changed during setup.")
    print(report["description"])
    stamp = {**report["fingerprint"], "profile": "dev" if dev else "runtime"}
    with tempfile.NamedTemporaryFile(
        mode="w", dir=VENV, prefix=".toolkit-ready.", delete=False
    ) as output:
        pending = Path(output.name)
        try:
            output.write(json.dumps(stamp, sort_keys=True) + "\n")
            output.close()
            pending.replace(VENV / ".toolkit-ready")
        finally:
            pending.unlink(missing_ok=True)
    return 0


def doctor() -> int:
    if os.environ.get("usage_python") == "true":
        with lease() as fd:
            print(readiness(fd)["description"], flush=True)
            subprocess.run(["/usr/bin/pacman-conf", "RootDir", "DBPath"], check=True)
            print("Host sync repositories in configuration order:", flush=True)
            subprocess.run(["/usr/bin/pacman-conf", "--repo-list"], check=True)
        return 0
    missing = [name for name in HOST_TOOLS if shutil.which(name) is None]
    for name in missing:
        print(f"Missing: {name}")
    needs_sudo = os.geteuid() != 0 and shutil.which("sudo") is None
    if needs_sudo:
        print("Missing: sudo (needed for chroot and host pacman operations)")
    if missing or needs_sudo:
        return 1
    print("OK")
    return 0


def dev_task(operation: str, fd: int) -> int:
    readiness(fd, dev=True)
    if operation not in ("fmt", "lint"):
        raise EnvironmentProblem(f"Unknown development task: {operation}")
    args = [
        VENV / "bin/ruff",
        "format" if operation == "fmt" else "check",
        "--no-cache",
        "--config",
        "pyproject.toml",
    ]
    if operation == "fmt" and os.environ.get("usage_check") == "true":
        args.append("--check")
    args.extend(sorted((ROOT / ".mise/lib").rglob("*.py")))
    args.append(ROOT / ".mise/tasks/check-installed")
    os.chdir(ROOT)
    os.set_inheritable(fd, True)
    os.execve(args[0], args, clean_env())


def package_worker(script: str, *args: str | Path) -> int:
    try:
        with lease() as fd:
            readiness(fd)
            os.set_inheritable(fd, True)
            os.execve(
                PYTHON,
                [PYTHON, "-IB", ROOT / ".mise/lib" / script, *args],
                clean_env(),
            )
    except (EnvironmentProblem, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


def main(operation: str) -> int:
    try:
        if operation == "binding":
            print(json.dumps(binding()))
            return 0
        if operation in WORKERS:
            return package_worker(WORKERS[operation])
        if operation == "doctor":
            return doctor()
        with lease(exclusive=operation == "sync") as fd:
            if operation == "sync":
                return sync(
                    fd,
                    dev=os.environ.get("usage_dev") == "true",
                    rebuild=os.environ.get("usage_rebuild") == "true",
                )
            return dev_task(operation, fd)
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as error:
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (EnvironmentProblem, ImportError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
