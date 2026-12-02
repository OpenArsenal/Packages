# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Select standalone or freshly built archives and publish with repo-add."""

import fnmatch
import glob
import locale
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from functools import cmp_to_key
from operator import attrgetter
from pathlib import Path

import pyalpm
from toolz.curried import groupby

sys.path.insert(0, str(Path(__file__).resolve().parent))
from host import create_dir, refresh, required
from records import NAME, read_packages

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pkg"))
from catalog import parse_recipe


def flag(name):
    return os.environ.get(f"usage_{name}") == "true"


def native_write(tool, db, targets, flags=()):
    help_text = subprocess.run(
        [tool, "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False
    ).stdout
    wait = ["--wait-for-lock"] if b"--wait-for-lock" in help_text else []
    return subprocess.run([tool, *wait, *flags, db, *targets], check=False).returncode


@dataclass(frozen=True)
class Archive:
    path: str
    name: str
    version: str


def identity(path, cwd=None, *, strict=False):
    result = subprocess.run(
        ["pacman", "-Qp", "--", path],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if strict else subprocess.DEVNULL,
        check=False,
    )
    if result.returncode or (strict and result.stderr):
        raise ValueError(
            f"unable to {'inspect matching archive' if cwd else 'read package metadata'}: {path}"
        )
    output = os.fsdecode(result.stdout)
    if strict:
        fields = re.fullmatch(rf"({NAME.pattern})[ \t]+([^\s/\x00]+)\n?", output)
    else:
        fields = re.fullmatch(r"(\S+)\s+(\S+)", output.rstrip("\n"))
    if not fields:
        raise ValueError(
            f"invalid metadata for {'matching archive: ' if cwd else ''}{path}"
        )
    return Archive(path, *fields.groups())


def matches(directory, pattern):
    """Expand a shell pattern while propagating directory enumeration errors."""
    path = Path(pattern)
    paths = [Path(path.anchor) if path.is_absolute() else directory]
    for part in path.parts[bool(path.anchor) :]:
        if glob.has_magic(part):
            matches = []
            for parent in paths:
                try:
                    names = os.listdir(parent)
                except FileNotFoundError, NotADirectoryError:
                    continue
                matches.extend(
                    parent / name
                    for name in names
                    if (part.startswith(".") or not name.startswith("."))
                    and fnmatch.fnmatchcase(name, part)
                )
            paths = matches
        else:
            paths = [parent / part for parent in paths]
    return sorted(paths, key=lambda p: locale.strxfrm(str(p)))


def candidates(directory, selector):
    exact = selector and not (
        glob.has_magic(selector) or "/" in selector or ".pkg.tar." in selector
    )
    pattern = (
        f"{glob.escape(selector)}-*.pkg.tar.*" if exact else selector or "*.pkg.tar.*"
    )
    paths = []
    if not directory.is_dir():
        raise ValueError(f"unable to enumerate package archives in {directory}")
    root = directory.resolve(strict=True)
    for path in matches(root, pattern):
        if path.name.endswith(".sig"):
            continue
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            if path.is_symlink() or not glob.has_magic(pattern):
                continue
            raise
        if not stat.S_ISREG(mode):
            continue
        if "\n" in str(path):
            raise ValueError("package archive path contains a newline")
        if exact and identity(f"./{path.name}", root).name != selector:
            continue
        paths.append(str(path))
    if not paths:
        return ()
    # GNU version-sort determines the first archive when package versions tie.
    data = subprocess.check_output(
        ["sort", "-uV"], input=os.fsencode("\n".join(paths) + "\n")
    )
    return tuple(os.fsdecode(data).rstrip("\n").split("\n"))


def newest(archives, compare=pyalpm.vercmp):
    def order(left, right):
        result = compare(left.version, right.version)
        if type(result) is not int or result not in (-1, 0, 1):
            raise ValueError(f"invalid version comparison result for {left.name}")
        return result

    groups = groupby(attrgetter("name"), archives)
    return tuple(
        max(groups[name], key=cmp_to_key(order)).path
        for name in sorted(groups, key=locale.strxfrm)
    )


def validate(directory, paths):
    root = directory.resolve(strict=True)
    for path in map(Path, paths):
        target = path.resolve(strict=True)
        if (
            not target.is_file()
            or target.parent != root
            or path.parent.resolve(strict=True) != root
        ):
            raise ValueError(
                f"selected archive is not a regular file inside REPO_DIR: {path}\n       copy the archive into {root} before running repo:update"
            )


def update(directory, db):
    selector = os.environ.get("usage_package", "")
    paths = candidates(directory, selector)
    if not paths:
        print(
            f"No matching package archives found in {directory} for: {selector or '<all>'}",
            file=sys.stderr,
        )
        return 1
    selected = newest(tuple(map(identity, paths)))
    validate(directory, selected)
    read_packages(Path(db))
    if flag("dry_run"):
        print(*selected, sep="\n")
        return 0
    status = create_dir(str(directory))
    if status:
        return status
    flags = [
        arg
        for key, arg in (
            ("new", "--new"),
            ("prevent_downgrade", "--prevent-downgrade"),
            ("include_sigs", "--include-sigs"),
        )
        if flag(key)
    ]
    status = native_write("repo-add", db, selected, flags)
    if not status and flag("refresh_sync"):
        return refresh(required("REPO_NAME"))
    return status


def recipe_outputs(recipe):
    srcinfo = recipe / ".SRCINFO"
    if srcinfo.is_file():
        data = srcinfo.read_bytes()
    else:
        data = subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=recipe)
    outputs = parse_recipe(str(recipe), os.fsdecode(data), "", locale.strxfrm).outputs
    if any(not NAME.fullmatch(name) for name in outputs):
        raise ValueError(f"invalid package outputs: {recipe}")
    return outputs


def publish_build(directory, db, recipe, marker):
    if not marker.is_file():
        raise ValueError(f"missing build marker for: {recipe.name}")
    stamp = marker.stat().st_mtime_ns
    outputs = recipe_outputs(recipe)
    if not outputs:
        raise ValueError(f"no package outputs declared for: {recipe.name}")
    selected = []
    for output in outputs:
        fresh = [
            p
            for p in candidates(directory, output)
            if Path(p).stat().st_mtime_ns > stamp
        ]
        if not fresh:
            raise ValueError(f"build completed but no new archive found for: {output}")
        if len(fresh) != 1:
            raise ValueError(
                f"multiple newly built archives found for: {output}\n  "
                + "\n  ".join(fresh)
            )
        print(f"==> Publishing: {output}", file=sys.stderr)
        selected.extend(fresh)
    validate(directory, selected)
    read_packages(Path(db))
    return native_write("repo-add", db, selected)


def main():
    try:
        locale.setlocale(locale.LC_COLLATE, "")
        directory, db = Path(required("REPO_DIR")), required("REPO_DB")
        if len(sys.argv) == 3:
            return publish_build(directory, db, *map(Path, sys.argv[1:]))
        return update(directory, db)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
