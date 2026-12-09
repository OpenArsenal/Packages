# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Select standalone or freshly built archives and publish with repo-add."""

import errno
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
from itertools import batched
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


def inspect_batch(paths, cwd, *, strict=False):
    try:
        result = subprocess.run(
            ["pacman", "-Qp", "--", *paths], cwd=cwd, capture_output=True, check=False
        )
    except OSError as exc:
        if exc.errno == errno.E2BIG and len(paths) > 1:
            middle = len(paths) // 2
            return inspect_batch(paths[:middle], cwd, strict=strict) + inspect_batch(
                paths[middle:], cwd, strict=strict
            )
        if strict:
            raise ValueError(
                f"unable to inspect package archive {paths[0]}: {exc}"
            ) from exc
        raise
    if result.returncode or (strict and result.stderr):
        subject = paths[0]
        if len(paths) > 1:
            subject += f" (first of {len(paths)} archives)"
            if result.stderr:
                subject += f"\n{os.fsdecode(result.stderr).rstrip()}"
        raise ValueError(
            f"unable to {'inspect matching archive' if cwd else 'read package metadata'}: {subject}"
        )
    output = os.fsdecode(result.stdout)
    # pacman emits one name/version row per successfully queried target, in input order.
    rows = (
        (output if strict else output.rstrip("\n"),)
        if len(paths) == 1
        else output.removesuffix("\n").split("\n")
    )
    if len(rows) != len(paths):
        raise ValueError("invalid metadata: pacman did not report one row per archive")
    if strict:
        pattern = rf"({NAME.pattern})[ \t]+([^\s/\x00]+)\n?"
    else:
        pattern = r"(\S+)\s+(\S+)"
    archives = []
    for path, row in zip(paths, rows, strict=True):
        fields = re.fullmatch(pattern, row)
        if not fields:
            raise ValueError(
                f"invalid metadata for {'matching archive: ' if cwd else ''}{path}"
            )
        archives.append(Archive(path, *fields.groups()))
    return archives


def inspect_archives(paths, cwd=None, *, strict=False):
    for batch in batched(paths, 64):
        yield from inspect_batch(batch, cwd, strict=strict)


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


def archive_root(directory):
    if not directory.is_dir():
        raise ValueError(f"unable to enumerate package archives in {directory}")
    return directory.resolve(strict=True)


def archive_paths(paths, *, globbed):
    for path in paths:
        if path.name.endswith(".sig"):
            continue
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            if path.is_symlink() or not globbed:
                continue
            raise
        if not stat.S_ISREG(mode):
            continue
        if "\n" in str(path):
            raise ValueError("package archive path contains a newline")
        yield str(path)


def version_sort(paths):
    paths = tuple(paths)
    if len(paths) < 2:
        return paths
    # GNU version-sort determines the first archive when package versions tie.
    data = subprocess.check_output(
        ["sort", "-uV"], input=os.fsencode("\n".join(paths) + "\n")
    )
    return tuple(os.fsdecode(data).rstrip("\n").split("\n"))


def named_archives(root, names):
    patterns = {name: f"{glob.escape(name)}-*.pkg.tar.*" for name in names}
    paths = archive_paths(
        sorted(
            (
                root / entry
                for entry in os.listdir(root)
                if any(fnmatch.fnmatchcase(entry, pat) for pat in patterns.values())
            ),
            key=lambda p: locale.strxfrm(str(p)),
        ),
        globbed=True,
    )
    groups = groupby(attrgetter("name"), inspect_archives(paths, root))
    for name, pattern in patterns.items():
        by_path = {
            a.path: a
            for a in groups.get(name, ())
            if fnmatch.fnmatchcase(Path(a.path).name, pattern)
        }
        yield tuple(by_path[path] for path in version_sort(by_path))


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
    root = archive_root(directory)
    if selector and not (
        glob.has_magic(selector) or "/" in selector or ".pkg.tar." in selector
    ):
        (archives,) = named_archives(root, (selector,))
    else:
        pattern = selector or "*.pkg.tar.*"
        paths = archive_paths(matches(root, pattern), globbed=glob.has_magic(pattern))
        archives = tuple(inspect_archives(version_sort(paths)))
    if not archives:
        print(
            f"No matching package archives found in {directory} for: {selector or '<all>'}",
            file=sys.stderr,
        )
        return 1
    selected = newest(archives)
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
    for output, archives in zip(
        outputs, named_archives(archive_root(directory), outputs), strict=True
    ):
        fresh = [
            archive.path
            for archive in archives
            if Path(archive.path).stat().st_mtime_ns > stamp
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
        return update(directory, db)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
