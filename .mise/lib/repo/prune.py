# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prune inspected repository entries while preserving published reachability."""

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from toolz import unique

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo.host import required
from repo.prune_capture import entry, remove_archives, stamp
from repo.publication import flag, inspect_archives
from repo.records import FILENAME, read_packages


def index(packages):
    names, files = set(), set()
    for package in packages:
        name = package.filename
        if not name or not FILENAME.fullmatch(name) or name.endswith(".sig"):
            raise ValueError("invalid published archive filename")
        if package.name in names or name in files:
            raise ValueError("duplicate published package or archive filename")
        names.add(package.name)
        files.add(name)
    if not files:
        raise ValueError("refusing to prune without indexed packages")
    return names, files


def retention_output(text):
    lines = text.split("\n")
    if lines == ["==> no candidate packages found for pruning", ""]:
        return ()
    if (
        len(lines) < 5
        or lines[0] != "==> Candidate packages:"
        or lines[-3] != ""
        or lines[-1] != ""
    ):
        raise ValueError("invalid paccache candidate output")
    summary = re.fullmatch(
        r"==> finished dry run: ([0-9]+) candidates \(disk space saved: [0-9]+(?:\.[0-9]+)? (?:[KMGTPE]i)?B\)",
        lines[-2],
    )
    entries = lines[1:-3]
    archives = [name for name in entries if not name.endswith(".sig")]
    if (
        not summary
        or int(summary[1]) != len(archives)
        or not archives
        or len(entries) != len(set(entries))
        or any(
            not FILENAME.fullmatch(name.removesuffix(".sig"))
            or name.removesuffix(".sig").endswith(".sig")
            for name in entries
        )
        or any(name[:-4] not in archives for name in entries if name.endswith(".sig"))
    ):
        raise ValueError("inconsistent paccache candidate output")
    return tuple(entries)


def chain(fd, root, name):
    seen = {}
    while True:
        if name in seen:
            raise ValueError(f"published archive symlink loop: {root / name}")
        info = entry(fd, name)
        seen[name] = stamp(info)
        if stat.S_ISREG(info.st_mode):
            return seen
        if not stat.S_ISLNK(info.st_mode):
            raise ValueError(f"expected regular repository archive: {root / name}")
        dest = root / os.readlink(name, dir_fd=fd)
        if dest.parent.resolve(strict=True) != root or dest.name in (".", "..", ""):
            raise ValueError(
                f"published archive symlink escapes repository: {root / name}"
            )
        name = dest.name


def removal_plan(orphans, retention, protected):
    # Native order follows orphan discovery. A signature belongs to its archive.
    return tuple(
        (name, "unindexed" if name in orphans else "old")
        for name in unique((*orphans, *retention))
        if name not in protected and not name.endswith(".sig")
    )


def prune(directory, db, fd):
    physical = directory.resolve(strict=True)
    db_stamp = stamp(db.stat())
    names, files = index(read_packages(db, missing_ok=False))
    protected = {}
    for name in files:
        protected.update(chain(fd, physical, name))
    # Protect adjacent signatures, including aliased signature backing files.
    for name in tuple(protected):
        try:
            entry(fd, name + ".sig")
        except FileNotFoundError:
            continue
        protected.update(chain(fd, physical, name + ".sig"))
    # REPO_DB may live outside the served directory. Protect its directory
    # entry and resolved bytes when they also appear in the archive scan.
    for path in (db, db.resolve(strict=True)):
        if path.parent.resolve(strict=True) == physical:
            protected[path.name] = stamp(entry(fd, path.name))

    def check():
        if (
            not os.path.samestat(directory.stat(), os.fstat(fd))
            or stamp(db.stat()) != db_stamp
        ):
            raise ValueError("repository directory or database changed during pruning")
        for name, expected in protected.items():
            if stamp(entry(fd, name)) != expected:
                raise ValueError(f"protected entry changed: {directory / name}")

    check()
    inspected = {
        name: stamp(entry(fd, name)) for name in os.listdir(fd) if ".pkg.tar." in name
    }
    args = [
        "paccache",
        "-d",
        "-v",
        "-c",
        str(directory),
        "-k",
        os.environ.get("usage_keep") or "2",
    ]
    age = os.environ.get("usage_min_atime")
    if age:
        args += ["--min-atime", age]
    native = subprocess.run(
        args, capture_output=True, check=False, env={**os.environ, "LC_ALL": "C"}
    )
    if native.stderr:
        sys.stderr.buffer.write(native.stderr)
    if native.returncode or native.stderr:
        raise ValueError("unable to select archives for pruning")
    retention = retention_output(os.fsdecode(native.stdout))
    if any(name not in inspected for name in retention):
        raise ValueError("paccache selected a missing repository entry")

    listed = set(retention)
    for name in retention:
        if (
            not name.endswith(".sig")
            and name + ".sig" in inspected
            and name + ".sig" not in listed
        ):
            raise ValueError("paccache omitted an inspected archive signature")
    if age and retention:
        # With --min-atime native find descends into subdirectories, while -v
        # reports basenames. Reject ambiguous matches before acting on them.
        def fail_walk(error):
            raise error

        for parent, _, children, _ in os.fwalk(".", dir_fd=fd, onerror=fail_walk):
            if parent != "." and listed.intersection(children):
                raise ValueError("ambiguous nested paccache candidate")
    chain_entries = {}

    def candidates():
        for name, expected in inspected.items():
            if name.endswith(".sig") or name in protected:
                continue
            if "\n" in name:
                raise ValueError(
                    f"invalid repository archive filename: {directory / name}"
                )
            regular = stat.S_ISREG(expected[3])
            if not regular and name not in listed:
                continue
            if not regular:
                for member, snapshot in chain(fd, physical, name).items():
                    chain_entries.setdefault(member, snapshot)
            yield str(directory / name)

    orphans = {}
    for package in inspect_archives(candidates(), strict=True):
        name = Path(package.path).name
        expected = inspected[name]
        if stamp(entry(fd, name)) != expected:
            raise ValueError(f"prune candidate changed: {directory / name}")
        if package.name not in names and stat.S_ISREG(expected[3]):
            orphans[name] = None
    plans = []
    for name, reason in removal_plan(orphans, retention, protected):
        members = [name]
        sig = name + ".sig"
        if sig in inspected and sig not in protected:
            if not (stat.S_ISREG(inspected[sig][3]) or stat.S_ISLNK(inspected[sig][3])):
                raise ValueError(f"invalid archive signature: {directory / sig}")
            members.append(sig)
        plans.append((name, reason, members))
    check()
    # The archive listing below misses symlink targets without an archive suffix.
    for name, expected in chain_entries.items():
        if stamp(entry(fd, name)) != expected:
            raise ValueError(f"prune candidate changed: {directory / name}")
    if {
        n: stamp(entry(fd, n)) for n in os.listdir(fd) if ".pkg.tar." in n
    } != inspected:
        raise ValueError("repository archive listing changed during pruning")
    if flag("dry_run"):
        for _, _, members in plans:
            for name in members:
                print(directory / name)
    elif plans:
        remove_archives(fd, directory, plans, inspected, check, quiet=flag("quiet"))


def main():
    try:
        directory, db = Path(required("REPO_DIR")), Path(required("REPO_DB"))
        fd = os.open(directory, os.O_DIRECTORY)
        try:
            prune(directory, db, fd)
        finally:
            os.close(fd)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
