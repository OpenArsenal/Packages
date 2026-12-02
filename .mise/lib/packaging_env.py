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
SYSTEM_PYTHON = Path("/usr/bin/python")
SYSTEM_ALPM = Path("/usr/lib/libalpm.so")
UV_TOOL = "aqua:astral-sh/uv"
DEV_TOOLS = {"hypothesis", "pytest", "ruff"}
LOADER_VARS = {"LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT"}

HOST_TOOLS = (
    "arch-nspawn",
    "bash",
    "bsdtar",
    "curl",
    "findmnt",
    "git",
    "gpg",
    "jq",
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
    dev: list[str]
    description: str


def clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in LOADER_VARS}


@contextmanager
def lease(root: Path, *, exclusive: bool = False) -> Iterator[int]:
    # The directory inode is stable across .venv replacements and shared by
    # consumers with different MISE_STATE_DIR values. No lock file is needed.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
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


def fingerprint(root: Path) -> dict[str, str]:
    project = root / "pyproject.toml"
    requirement = tomllib.loads(project.read_text())["project"]["requires-python"]
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sys.implementation.name != "cpython"
    ):
        raise EnvironmentProblem(
            "native ABI incompatible: expected x86_64 Linux with distro CPython"
        )
    if requirement != f"=={minor}.*":
        raise EnvironmentProblem(
            f"native ABI incompatible: system CPython {minor} does not meet {requirement}; "
            "review a new Python minor before provisioning"
        )
    if Path(sys._base_executable).resolve() != SYSTEM_PYTHON.resolve(strict=True):
        raise EnvironmentProblem(
            f"native ABI incompatible: expected distro interpreter {SYSTEM_PYTHON}"
        )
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
        "python": platform.python_version(),
        "abi": sysconfig.get_config_var("SOABI"),
        "libalpm": str(library),
        "libalpm_sha256": digest(library),
        "lock_sha256": digest(root / "uv.lock"),
        "project_sha256": digest(project),
    }


def binding(root: Path) -> Binding:
    import pyalpm
    import toolz.curried

    venv = root / ".venv"
    if (
        Path(sys.prefix).resolve() != venv
        or "include-system-site-packages = false"
        not in (venv / "pyvenv.cfg").read_text().splitlines()
    ):
        raise EnvironmentProblem("expected an isolated toolkit virtual environment")
    extension = Path(pyalpm.__file__).resolve()
    if not extension.is_relative_to(venv) or not Path(
        toolz.curried.__file__
    ).resolve().is_relative_to(venv):
        raise EnvironmentProblem(
            "pyalpm and Toolz must come from the toolkit environment"
        )
    current = fingerprint(root)
    loaded = {
        line.split(maxsplit=5)[-1]
        for line in Path("/proc/self/maps").read_text().splitlines()
        if re.search(r"/libalpm\.so\.", line)
    }
    if loaded != {current["libalpm"]} or pyalpm.vercmp("1:1.0-1", "2.0-1") <= 0:
        raise EnvironmentProblem(
            "native ABI incompatible: unexpected loaded libalpm or version comparison"
        )
    dev = []
    for name in sorted(DEV_TOOLS):
        try:
            version(name)
        except PackageNotFoundError:
            continue
        if name == "hypothesis" or os.access(venv / "bin" / name, os.X_OK):
            dev.append(name)
    return {
        "fingerprint": current,
        "dev": dev,
        "description": (
            f"Python {current['python']} ({current['abi']}) via {SYSTEM_PYTHON}\n"
            f"pyalpm {pyalpm.version()} at {extension}\n"
            f"libalpm {current['libalpm']} (sha256 {current['libalpm_sha256']})"
        ),
    }


def probe(root: Path, expected: dict[str, str], fd: int | None) -> Binding:
    result = subprocess.run(
        [root / ".venv/bin/python", "-IB", Path(__file__).resolve(), "binding"],
        env=clean_env(),
        capture_output=True,
        text=True,
        check=False,
        pass_fds=() if fd is None else (fd,),
    )
    if result.returncode:
        detail = result.stderr.strip() or f"binding probe exited {result.returncode}"
        raise EnvironmentProblem(
            f"native ABI incompatible or damaged environment: {detail}"
        )
    report = json.loads(result.stdout)
    if report["fingerprint"] != expected:
        raise EnvironmentProblem("Python or native inputs changed during validation")
    return report


def readiness(
    root: Path, fd: int | None, *, dev: bool = False, check_groups: bool = False
) -> Binding:
    venv = root / ".venv"
    if not venv.exists() and not venv.is_symlink():
        raise EnvironmentProblem(
            "Python environment not ready: missing .venv. Run mise run py:sync from the toolkit checkout."
        )
    if venv.is_symlink() or not venv.is_dir():
        raise EnvironmentProblem(
            "Python environment not ready: .venv must be a real directory. Inspect it before provisioning."
        )
    stamp_path = venv / ".toolkit-ready"
    try:
        if stamp_path.is_symlink() or not stamp_path.is_file():
            raise ValueError("unsafe or missing readiness stamp")
        if not (venv / "bin/python").is_file() or not os.access(
            venv / "bin/python", os.X_OK
        ):
            raise ValueError("missing or non-executable interpreter")
        stamp = json.loads(stamp_path.read_text())
        if not isinstance(stamp, dict):
            raise TypeError("readiness stamp is not an object")
    except (OSError, ValueError, TypeError) as error:
        raise EnvironmentProblem(
            "Python environment not ready: incomplete provisioning or invalid readiness stamp. "
            "Inspect .venv or run mise run py:sync --rebuild."
        ) from error

    current = fingerprint(root)
    # Phase 4 stamps are plain fingerprints. Keep them usable without writes.
    for key in ("project_sha256", "lock_sha256"):
        if stamp.get(key) != current[key]:
            raise EnvironmentProblem(
                "Python environment not ready: dependency configuration changed (pyproject.toml or uv.lock). "
                "Run mise run py:sync --rebuild."
            )
    if any(stamp.get(key) != value for key, value in current.items()):
        raise EnvironmentProblem(
            "Python environment not ready: native ABI fingerprint changed (Python or libalpm). "
            "Run mise run py:sync --rebuild for a supported native stack."
        )
    try:
        report = probe(root, current, fd)
    except EnvironmentProblem as error:
        raise EnvironmentProblem(
            f"Python environment not ready: {error}. Run mise run py:sync --rebuild."
        ) from error
    if (
        dev or (check_groups and (stamp.get("profile") == "dev" or report["dev"]))
    ) and set(report["dev"]) != DEV_TOOLS:
        raise EnvironmentProblem(
            "Python environment not ready: missing requested development dependencies. "
            "Run mise run py:sync --dev --rebuild."
        )
    return report


def pinned_uv(root: Path) -> Path:
    result = subprocess.run(
        ["mise", "-C", root, "which", "uv", "--tool", UV_TOOL],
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


def sync(root: Path, fd: int, *, dev: bool, rebuild: bool) -> int:
    venv = root / ".venv"
    if os.path.lexists(root / ".venv.setup"):
        raise EnvironmentProblem(
            "Legacy .venv.setup guard exists. Verify that no old setup is running before removing it."
        )
    exists = os.path.lexists(venv)
    if exists and not rebuild:
        report = readiness(root, fd, dev=dev, check_groups=True)
        print(
            "Python environment already ready (development)."
            if report["dev"]
            else "Python environment already ready (runtime)."
        )
        return 0
    if venv.is_symlink() or (exists and not venv.is_dir()):
        raise EnvironmentProblem(
            "Refusing to rebuild a symlink or non-directory .venv. Inspect it manually."
        )

    before = fingerprint(root)
    uv = pinned_uv(root)
    if not os.access("/usr/bin/ninja", os.X_OK):
        raise EnvironmentProblem("Missing native prerequisite: distro ninja.")
    subprocess.run([uv, "--version"], env=clean_env(), check=True)

    if exists:
        backup = Path(tempfile.mkdtemp(dir=root, prefix=".venv-backup."))
        venv.rename(backup / ".venv")
        print(f"Previous Python environment saved at: {backup / '.venv'}", flush=True)
    print(
        f"Provisioning at {venv}; inspect this path if setup is interrupted.",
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
                "--python",
                SYSTEM_PYTHON,
                "--no-managed-python",
                "--no-python-downloads",
                *(["--group", "dev"] if dev else []),
            ],
            cwd=root,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": os.environ["HOME"],
                "XDG_CONFIG_HOME": config,
                "UV_PROJECT_ENVIRONMENT": str(venv),
            },
            check=False,
            pass_fds=(fd,),
        )
    if result.returncode:
        print(f"Python setup failed; inspect {venv} before retrying.", file=sys.stderr)
        return result.returncode if result.returncode > 0 else 128 - result.returncode
    report = probe(root, before, fd)
    if set(report["dev"]) != (DEV_TOOLS if dev else set()):
        raise EnvironmentProblem(
            "Provisioned Python environment does not match the requested dependency group."
        )
    if before != fingerprint(root):
        raise EnvironmentProblem("Python or native inputs changed during setup.")
    print(report["description"])
    stamp = {**before, "profile": "dev" if dev else "runtime"}
    with tempfile.NamedTemporaryFile(
        mode="w", dir=venv, prefix=".toolkit-ready.", delete=False
    ) as output:
        pending = Path(output.name)
        try:
            output.write(json.dumps(stamp, sort_keys=True) + "\n")
            output.close()
            pending.replace(venv / ".toolkit-ready")
        finally:
            pending.unlink(missing_ok=True)
    return 0


def doctor(root: Path) -> int:
    if os.environ.get("usage_python") == "true":
        with lease(root) as fd:
            print(readiness(root, fd)["description"], flush=True)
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


def dev_task(root: Path, operation: str, fd: int) -> int:
    readiness(root, fd, dev=True)
    env = clean_env()
    venv = root / ".venv"
    if operation == "test":
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("PYTEST_PLUGINS", None)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        args = [
            venv / "bin/python",
            "-IB",
            "-m",
            "pytest",
            "-c",
            "pyproject.toml",
            "-p",
            "no:cacheprovider",
            "tests/packaging-python",
        ]
    else:
        flags = (
            ["--check"]
            if operation == "fmt" and os.environ.get("usage_check") == "true"
            else []
        )
        args = [
            venv / "bin/ruff",
            "format" if operation == "fmt" else "check",
            "--no-cache",
            "--config",
            "pyproject.toml",
            *flags,
            ".mise/lib/packaging_env.py",
            ".mise/tasks/doctor",
            *sorted((root / ".mise/tasks/py").iterdir()),
            *sorted((root / ".mise/scripts").glob("planner_*.py")),
            ".mise/lib/pkg/installed_check.py",
            ".mise/lib/pkg/codec.py",
            ".mise/lib/pkg/staging.py",
            ".mise/lib/pkg/update.py",
            ".mise/lib/pkg/catalog.py",
            ".mise/lib/pkg/native_probe.py",
            ".mise/lib/pkg/native_trust.py",
            ".mise/tasks/pkg/update",
            ".mise/lib/aur/import_recipe.py",
            ".mise/tasks/aur/import",
            ".mise/lib/pkg/clean.py",
            ".mise/lib/pkg/installed_selection.py",
            *sorted((root / ".mise/lib/repo").glob("*.py")),
            ".mise/tasks/check-installed",
            ".mise/tasks/pkg/clean",
            ".mise/tasks/pkg/select-installed",
            *sorted(
                path
                for path in (root / ".mise/tasks/repo").iterdir()
                if path.suffix != ".toml"
            ),
            "tests/packaging-python",
        ]
    os.chdir(root)
    os.set_inheritable(fd, True)
    os.execve(args[0], args, env)


def installed_checker() -> int:
    for name in ("pacman", "nvchecker", "timeout"):
        if shutil.which(name) is None:
            print(f"Missing tool: {name}", file=sys.stderr)
            return 1
    repository = (
        os.environ.get("PKGBUILDS_ROOT") or os.environ.get("MISE_CONFIG_ROOT") or ROOT
    )
    source_name = os.environ.get("PACKAGES_DIR") or f"{repository}/packages"
    source = Path(source_name)
    if not source.is_dir() or not os.access(source, os.R_OK | os.X_OK):
        print(
            f"error: package source directory does not exist or is inaccessible: {source_name}",
            file=sys.stderr,
        )
        return 1
    return package_worker("pkg/installed_check.py", source.resolve(), sys.argv[0])


def package_worker(script: str, *args: str | Path) -> int:
    try:
        with lease(ROOT) as fd:
            readiness(ROOT, fd)
            python = ROOT / ".venv/bin/python"
            os.set_inheritable(fd, True)
            os.execve(
                python,
                [
                    python,
                    "-IB",
                    ROOT / ".mise/lib" / script,
                    *args,
                ],
                clean_env(),
            )
    except (EnvironmentProblem, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


def main(operation: str) -> int:
    try:
        if operation == "publish-build" and len(sys.argv) == 4:
            return package_worker("repo/publication.py", *sys.argv[2:])
        if operation == "binding":
            print(json.dumps(binding(ROOT)))
            return 0
        if operation == "require":
            # Called by the Phase 4 shell bridge while it holds a shared lease.
            print(readiness(ROOT, None)["description"])
            return 0
        if operation == "doctor":
            return doctor(ROOT)
        with lease(ROOT, exclusive=operation == "sync") as fd:
            if operation == "sync":
                return sync(
                    ROOT,
                    fd,
                    dev=os.environ.get("usage_dev") == "true",
                    rebuild=os.environ.get("usage_rebuild") == "true",
                )
            return dev_task(ROOT, operation, fd)
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as error:
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except (EnvironmentProblem, ImportError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
