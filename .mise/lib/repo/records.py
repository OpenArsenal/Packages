# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read published facts from member-bounded desc records through libarchive."""

import os
import re
import stat
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]*")
FILENAME = re.compile(r"[^\s/]+\.pkg\.tar\.[a-zA-Z0-9]+")


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    filename: str | None
    provides: tuple[str, ...]


def parse_desc(data: bytes) -> Package:
    fields = {}
    key = None
    for line in os.fsdecode(data).split("\n"):
        if re.fullmatch(r"%[A-Z0-9_]+%", line):
            if line in fields:
                raise ValueError
            key = line
            fields[key] = []
        elif not line:
            key = None
        elif key is None or "\0" in line:
            raise ValueError
        else:
            fields[key].append(line)
    (name,) = fields["%NAME%"]
    (version,) = fields["%VERSION%"]
    (filename,) = fields.get("%FILENAME%", [None])
    if not NAME.fullmatch(name) or not re.fullmatch(r"[^\s/]+", version):
        raise ValueError
    return Package(name, version, filename, tuple(fields.get("%PROVIDES%", ())))


def read_packages(database: Path, *, missing_ok: bool = True) -> tuple[Package, ...]:
    try:
        metadata = database.stat()
    except FileNotFoundError:
        if missing_ok and not database.is_symlink():
            return ()
        raise
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"unable to inspect repository database: {database}")
    records = []
    directories = set()
    described = set()
    try:
        with subprocess.Popen(
            ["bsdtar", "-cf", "-", "--format=pax", f"@{database}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as producer:
            with (
                producer.stdout as stream,
                tarfile.open(fileobj=stream, mode="r|", stream=True) as archive,
            ):
                for member in archive:
                    parts = Path(member.name).parts
                    if not parts:
                        continue
                    if parts[0] in ("/", "..") or len(parts) > 2:
                        raise ValueError
                    directories.add(parts[0])
                    if parts[1:] == ("desc",):
                        if parts[0] in described or not member.isfile():
                            raise ValueError
                        described.add(parts[0])
                        records.append(parse_desc(archive.extractfile(member).read()))
                while stream.read(65536):
                    pass
            if producer.wait():
                raise OSError
        current = database.stat()
        if (metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns) != (
            current.st_dev,
            current.st_ino,
            current.st_ctime_ns,
        ):
            raise ValueError
        if directories != described:
            raise ValueError
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ValueError(f"unable to inspect repository database: {database}") from exc
    except (KeyError, ValueError) as exc:
        raise ValueError(
            f"incomplete repository package metadata in: {database}"
        ) from exc
    return tuple(records)
