# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect an exact requirement using pacman's native target selection."""

import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_trust import copy_trust


class InspectionError(ValueError):
    """An incomplete inspection must stop the update."""


def configured(args: list[str], *keys: str) -> list[str]:
    result = subprocess.run([*args, *keys], capture_output=True, text=True, check=False)
    if result.returncode or result.stderr:
        raise InspectionError(
            f"unable to read pacman configuration: {result.stderr.strip()}"
        )
    return result.stdout.splitlines()


def absolute(args: list[str], key: str) -> Path:
    rows = configured(args, key)
    if len(rows) != 1 or not Path(rows[0]).is_absolute():
        raise InspectionError(f"invalid effective pacman {key}")
    return Path(rows[0])


def read_record(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise InspectionError(f"expected a regular database file: {path}")
        return stream.read()


def descriptor(data: bytes, directory: bytes) -> dict[bytes, list[bytes]]:
    fields = {}
    for stanza in re.split(rb"\n\n+", data.strip(b"\n")):
        key, *values = stanza.split(b"\n")
        if (
            not re.fullmatch(rb"%[A-Z0-9_]+%", key)
            or (not values and key != b"%URL%")
            or key in fields
            or b"\0" in stanza
        ):
            raise ValueError
        fields[key] = values
    (name,) = fields[b"%NAME%"]
    (version,) = fields[b"%VERSION%"]
    if not name or not version or name + b"-" + version != directory:
        raise ValueError
    return fields


def local_database(db: Path) -> None:
    local = db / "local"
    marker = local / "ALPM_DB_VERSION"
    if not marker.is_file() or not re.fullmatch(
        rb"[1-9][0-9]*\n?", read_record(marker)
    ):
        raise InspectionError(
            f"local database is uninitialized or damaged: inspect {marker}"
        )
    # libalpm can resolve a sync target without reading damaged installed
    # descriptors. Check their identity and the mandatory local files record.
    for directory in local.iterdir():
        if directory == marker:
            continue
        try:
            if directory.name == "CACHY_UPDATE_NOTICE":
                # CachyOS pacman keeps its last notice ID beside the package records.
                if not stat.S_ISREG(directory.lstat().st_mode):
                    raise ValueError
                continue
            descriptor(read_record(directory / "desc"), os.fsencode(directory.name))
            files = directory / "files"
            if not files.is_file():
                raise ValueError
            for stanza in re.split(rb"\n\n+", read_record(files).strip(b"\n")):
                if stanza and stanza.split(b"\n", 1)[0] not in (
                    b"%FILES%",
                    b"%BACKUP%",
                ):
                    raise ValueError
        except (ValueError, KeyError, OSError) as exc:
            raise InspectionError(
                f"incomplete local package database: inspect {directory}"
            ) from exc


def check_archive(path: Path) -> None:
    # Use libarchive for the native archive formats and compression filters.
    # Validate member boundaries without extracting package data to disk.
    try:
        with subprocess.Popen(
            ["bsdtar", "-cf", "-", "--format=pax", f"@{path}"], stdout=subprocess.PIPE
        ) as unpack:
            with (
                unpack.stdout,
                tarfile.open(fileobj=unpack.stdout, mode="r|", stream=True) as archive,
            ):
                members = set()
                descriptions = set()
                for entry in archive:
                    parts = Path(entry.name).parts
                    if not parts:
                        continue
                    members.add(parts[0])
                    if parts[1:] != ("desc",):
                        continue
                    if not entry.isfile() or parts[0] in descriptions:
                        raise ValueError
                    fields = descriptor(
                        archive.extractfile(entry).read(), os.fsencode(parts[0])
                    )
                    (filename,) = fields[b"%FILENAME%"]
                    if not filename or b"/" in filename:
                        raise ValueError
                    descriptions.add(parts[0])
                if descriptions != members:
                    raise ValueError
                # Consume the filter trailer and check its process status.
                while unpack.stdout.read(65536):
                    pass
            if unpack.wait():
                raise ValueError
    except (KeyError, ValueError, OSError, tarfile.TarError, EOFError) as exc:
        raise InspectionError(
            f"incomplete native repository database: inspect {path}"
        ) from exc


def inspect_repositories(conf: list[str], db: Path) -> bool:
    default = configured(conf, "SigLevel")
    signed = False
    for name in configured(conf, "--repo-list"):
        origin = db / "sync" / f"{name}.db"
        check_archive(origin)
        policy = configured(conf, "--repo", name, "SigLevel") or default
        levels = set(" ".join(policy).split())
        signed |= "DatabaseRequired" in levels or (
            "DatabaseNever" not in levels
            and os.path.lexists(origin.with_suffix(".db.sig"))
        )
    return signed


def guarded_lookup(target: str, options: list[str]) -> None:
    if os.getpid() != 1 or not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise InspectionError("pacman lookup requires the private read-only view")
    if options and (len(options) != 2 or options[0] != "--config"):
        raise InspectionError("invalid inspection configuration")
    conf = ["pacman-conf", *options]
    db = absolute(conf, "DBPath")
    if not os.statvfs(db).f_flag & os.ST_RDONLY:
        raise InspectionError(f"pacman DBPath is outside the read-only view: {db}")
    local_database(db)
    private = Path(os.environ["HOME"])
    ring = private / "gpg"
    ring.mkdir(mode=0o700)
    if inspect_repositories(conf, db):
        copy_trust(absolute(conf, "GPGDir"), ring)
    os.execvp(
        "pacman",
        [
            "pacman",
            *options,
            "--dbpath",
            str(db),
            "--gpgdir",
            str(ring),
            "--sync",
            "--print",
            "--print-format",
            "%n",
            "--noconfirm",
            "--nodeps",
            "--nodeps",
            target,
        ],
    )


def mount_view(view: Path, private: Path, args: list[str]) -> None:
    # Invoked only in a new, private user/mount namespace. Keep the caller's
    # uid and group. Drop namespace capabilities before executing pacman.
    if os.getpid() != 1:
        raise InspectionError("pacman mount setup requires its private PID namespace")
    cwd = os.getcwd()
    subprocess.run(
        ["/usr/bin/mount", "-n", "-o", "rbind,ro=recursive", "/", view], check=True
    )
    for path in (private, Path("/dev/null")):
        subprocess.run(
            ["/usr/bin/mount", "-n", "--bind", path, view / path.relative_to("/")],
            check=True,
        )
    os.chroot(view)
    os.chdir(cwd)
    os.execv(
        "/usr/bin/setpriv",
        [
            "setpriv",
            "--no-new-privs",
            "--bounding-set=-all",
            "--inh-caps=-all",
            "--ambient-caps=-all",
            "/usr/bin/python3",
            "-ISB",
            str(Path(__file__).resolve()),
            "lookup",
            *args,
        ],
    )


def inspect_target(target: str, config: Path | None = None) -> bool:
    if not target or target.startswith("-"):
        raise InspectionError(f"invalid native dependency target: {target!r}")
    options = ["--config", str(config)] if config else []
    try:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="pkg-probe-") as tmp:
            private = Path(tmp) / "work"
            view = Path(tmp) / "root"
            view.mkdir()
            private.mkdir(mode=0o700)
            cmd = [
                "/usr/bin/unshare",
                "--map-current-user",
                "--mount",
                "--propagation",
                "private",
                "--net",
                "--pid",
                "--mount-proc",
                "--fork",
                "--kill-child",
                "--keep-caps",
                "/usr/bin/python3",
                "-ISB",
                str(Path(__file__).resolve()),
                str(view),
                str(private),
                target,
                *options,
            ]
            result = subprocess.run(
                cmd,
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env={
                    **os.environ,
                    "LC_ALL": "C",
                    "HOME": str(private),
                    "TMPDIR": str(private),
                },
            )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise InspectionError(
            f"cannot inspect native dependency {target}: {exc}"
        ) from exc
    message = os.fsdecode(result.stderr).strip()
    if (
        result.returncode == 1
        and not result.stdout
        and message == f"error: target not found: {target.split('/', 1)[-1]}"
    ):
        return False
    if (
        result.returncode == 1
        and message
        == "error: failed to prepare transaction (package architecture is not valid)"
        and re.fullmatch(
            rb":: package [^\n]+ does not have a valid architecture\n", result.stdout
        )
    ):
        return False
    if message.startswith("unshare:"):
        raise InspectionError(
            f"read-only pacman inspection requires unprivileged namespaces: {message}"
        )
    if (
        result.returncode == 0
        and result.stdout.strip()
        and not any(
            line.startswith(("error:", "warning:")) for line in message.splitlines()
        )
    ):
        return True
    raise InspectionError(
        f"cannot inspect native dependency {target}: {message or f'native exit {result.returncode}'}"
    )


if __name__ == "__main__":
    try:
        if sys.argv[1] == "lookup":
            guarded_lookup(sys.argv[2], sys.argv[3:])
        else:
            mount_view(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"native dependency inspection: {error}")
