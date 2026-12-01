# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 2 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the toolkit interpreter and native binding without opening a live DB."""

import json
import platform
import re
import sys
import sysconfig
import tomllib
from hashlib import file_digest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENV = ROOT / ".venv"
SYSTEM_PYTHON = Path("/usr/bin/python")
SYSTEM_ALPM = Path("/usr/lib/libalpm.so")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fingerprint() -> dict[str, str]:
    project = ROOT / "pyproject.toml"
    requirement = tomllib.loads(project.read_text())["project"]["requires-python"]
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sys.implementation.name != "cpython"
    ):
        raise ValueError("expected x86_64 Linux with distro CPython")
    if requirement != f"=={minor}.*":
        raise ValueError(
            f"system CPython {minor} does not meet {requirement}; review a new Python minor before provisioning"
        )
    if Path(sys._base_executable).resolve() != SYSTEM_PYTHON.resolve(strict=True):
        raise ValueError(f"expected distro interpreter {SYSTEM_PYTHON}")
    library = SYSTEM_ALPM.resolve(strict=True)
    return {
        "python": platform.python_version(),
        "abi": sysconfig.get_config_var("SOABI"),
        "libalpm": str(library),
        "libalpm_sha256": digest(library),
        "lock_sha256": digest(ROOT / "uv.lock"),
        "project_sha256": digest(project),
    }


def binding() -> tuple[str, str]:
    import pyalpm
    import toolz.curried

    if (
        Path(sys.prefix).resolve() != VENV
        or "include-system-site-packages = false"
        not in (VENV / "pyvenv.cfg").read_text().splitlines()
    ):
        raise ValueError("expected an isolated toolkit virtual environment")
    extension = Path(pyalpm.__file__).resolve()
    if not extension.is_relative_to(VENV) or not Path(
        toolz.curried.__file__
    ).resolve().is_relative_to(VENV):
        raise ValueError("pyalpm and Toolz must come from the toolkit environment")
    # Inspect this process, not a loader simulation or just the linked SONAME.
    mappings = Path("/proc/self/maps").read_text().splitlines()
    loaded = {
        line.split(maxsplit=5)[-1]
        for line in mappings
        if re.search(r"/libalpm\.so\.", line)
    }
    if loaded != {str(SYSTEM_ALPM.resolve(strict=True))}:
        raise ValueError(f"unexpected libalpm mappings {sorted(loaded)}")
    if pyalpm.vercmp("1:1.0-1", "2.0-1") <= 0:
        raise ValueError("pyalpm failed an epoch comparison")
    return str(extension), str(pyalpm.version())


def main(mode: str) -> None:
    current = fingerprint()
    if mode == "fingerprint":
        print(json.dumps(current, sort_keys=True))
    elif mode == "binding":
        extension, version = binding()
        print(f"Python {current['python']} ({current['abi']}) via {SYSTEM_PYTHON}")
        print(f"pyalpm {version} at {extension}")
        print(f"libalpm {current['libalpm']} (sha256 {current['libalpm_sha256']})")
    else:
        raise ValueError(f"unknown check {mode!r}")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (ImportError, OSError, ValueError) as exc:
        sys.exit(f"Python environment: {exc}")
