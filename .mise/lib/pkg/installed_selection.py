# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Select actual published outputs after checking their local provenance."""

import locale
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path


def query(*args: str, failure: str) -> bytes:
    try:
        result = subprocess.run(
            args, capture_output=True, env={**os.environ, "LC_ALL": "C"}, check=False
        )
    except OSError as error:
        raise ValueError(failure) from error
    if result.returncode or result.stderr.rstrip(b"\n"):
        raise ValueError(failure)
    return result.stdout


def candidates(root: Path) -> tuple[list[str], dict[bytes, list[str]]]:
    directories = []
    by_output = defaultdict(list)
    for directory in sorted(root.iterdir(), key=lambda p: locale.strxfrm(p.name)):
        if directory.name.startswith(".") or not (directory / "PKGBUILD").is_file():
            continue
        directories.append(directory.name)
        source = directory / ".SRCINFO"
        if source.is_file():
            data = source.read_bytes()
        else:
            data = subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=directory)
        prefix = b"pkgname = "
        outputs = {
            s[len(prefix) :]
            for line in data.split(b"\n")
            if (s := line.lstrip()).startswith(prefix) and s[len(prefix) :].strip()
        }
        if not outputs:
            raise ValueError(f"error: no package outputs declared: {directory}")
        for output in outputs:
            by_output[output].append(directory.name)
    return directories, by_output


def complete(path: Path, name: bytes, version: bytes) -> bool:
    if not path.is_file():
        return False
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    required = {b"%NAME%": name, b"%VERSION%": version, b"%PACKAGER%": None}
    seen = set()
    for stanza in re.split(b"\n\n+", raw.strip(b"\n")):
        key, *values = stanza.split(b"\n")
        if (
            not re.fullmatch(rb"%[A-Z0-9_]+%", key)
            or (not values and key != b"%URL%")
            or b"\0" in stanza
        ):
            return False
        if key in required:
            if key in seen or len(values) != 1 or not values[0].strip():
                return False
            if required[key] is not None and values[0] != required[key]:
                return False
            seen.add(key)
    return seen == required.keys()


def packager(mode: str, target: str, failure: str) -> bytes:
    info = query("pacman", mode, "--", target, failure=failure)
    for line in info.split(b"\n"):
        key, separator, value = line.partition(b":")
        if separator and key.strip() == b"Packager":
            return value.lstrip()
    return b""


def inventories(repo: str) -> tuple[set[bytes], dict[bytes, bytes]]:
    sync = query(
        "pacman",
        "-Sl",
        "--",
        repo,
        failure=f"error: pacman repository unavailable: {repo}\n       configure and refresh the repository before selecting installed packages",
    )
    published = set()
    for row in sync.split(b"\n"):
        parts = row.split()
        if parts:
            if len(parts) < 3 or parts[0] != os.fsencode(repo):
                raise ValueError(f"error: invalid pacman repository listing: {repo}")
            published.add(parts[1])
    installed = {}
    for row in query(
        "pacman", "-Q", failure="error: unable to list installed packages"
    ).split(b"\n"):
        parts = row.split()
        if parts:
            if len(parts) != 2 or b"/" in row or parts[0] in installed:
                raise ValueError("error: invalid installed package listing")
            installed[parts[0]] = parts[1]
    return published, installed


def qualifying(
    outputs: set[bytes], installed: dict[bytes, bytes], repo: str
) -> list[bytes]:
    if not outputs:
        return []
    failure = "error: unable to resolve pacman DBPath"
    db = query("pacman-conf", "DBPath", failure=failure).rstrip(b"\n")
    if not db.startswith(b"/") or b"\n" in db:
        raise ValueError(failure)
    local = Path(os.fsdecode(db)) / "local"
    matches = []
    for output in sorted(outputs):
        name = os.fsdecode(output)
        version = installed[output]
        if not complete(
            local / os.fsdecode(output + b"-" + version) / "desc", output, version
        ):
            raise ValueError(f"error: incomplete installed package descriptor: {name}")
        owner = packager(
            "-Qi", name, f"error: unable to read installed package metadata: {name}"
        )
        if owner in (b"", b"None"):
            raise ValueError(
                f"error: missing packager in installed package metadata: {name}"
            )
        target = f"{repo}/{name}"
        failure = f"error: unable to read repository package metadata: {target}"
        remote = packager("-Si", target, failure)
        if remote in (b"", b"None"):
            raise ValueError(failure)
        if remote == owner:
            matches.append(output)
    return matches


def resolve(
    directories: list[str], by_output: dict[bytes, list[str]], matches: list[bytes]
) -> tuple[list[str], list[str]]:
    selected = {by_output[o][0] for o in matches if len(by_output[o]) == 1}
    warnings = []
    for output in sorted(matches):
        choices = by_output[output]
        if selected.isdisjoint(choices):
            name = os.fsdecode(output)
            if name in choices:
                selected.add(name)
            else:
                warnings.append(
                    f"warning: ambiguous installed package '{name}'; skipping source selection"
                )
    return [name for name in directories if name in selected], warnings


def write_selected(destination: str, selected: list[str]) -> None:
    if os.path.lexists(destination) and not os.path.isfile(destination):
        raise ValueError(f"error: invalid package selection destination: {destination}")
    tmp = None
    # A signal between file creation and recording its path must also clean up.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        with tempfile.NamedTemporaryFile(
            dir=os.path.dirname(destination) or ".",
            prefix=os.path.basename(destination) + ".",
            delete=False,
        ) as stage:
            tmp = stage.name
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            for name in selected:
                stage.write(os.fsencode(name) + b"\n")
        os.replace(tmp, destination)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def terminate(number, frame):
    raise SystemExit(128 + number)


def main() -> int:
    for key in ("PACKAGES_DIR", "PACKAGES_FILE", "REPO_NAME"):
        if not os.environ.get(key):
            print(f"error: {key} not set", file=sys.stderr)
            return 1
    source, destination, repo = (
        os.environ[k] for k in ("PACKAGES_DIR", "PACKAGES_FILE", "REPO_NAME")
    )
    try:
        root = Path(source)
        if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
            raise ValueError(
                f"error: package source directory missing or unreadable: {source}"
            )
        locale.setlocale(locale.LC_COLLATE, "")
        published, installed = inventories(repo)
        directories, by_output = candidates(root)
        matches = qualifying(
            published.intersection(installed, by_output), installed, repo
        )
        selected, warnings = resolve(directories, by_output, matches)
        for warning in warnings:
            print(warning, file=sys.stderr)
        if os.environ.get("usage_dry_run") == "true":
            print("\n".join(selected))
        else:
            signal.signal(signal.SIGTERM, terminate)
            write_selected(destination, selected)
            print(f"Wrote {len(selected)} package(s) to {destination}")
        return 0
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    except subprocess.CalledProcessError:
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
