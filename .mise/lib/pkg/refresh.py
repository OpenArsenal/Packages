# SPDX-License-Identifier: GPL-3.0-or-later
"""Refresh the selected build recipe before resolving its dependencies."""

import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from pkg.update import check_originals, generate_info, original_bytes, publish


def release_bump(previous: bytes, current: bytes) -> bool:
    """Only rehash a version substitution in a single, versioned release archive."""

    def parts(data):
        rows = (line.partition(b" = ") for line in data.splitlines())
        fields = [(key.strip(), value.strip()) for key, sep, value in rows if sep]
        version = next((v for k, v in fields if k == b"pkgver"), None)
        sources = [
            (k, v) for k, v in fields if k == b"source" or k.startswith(b"source_")
        ]
        sums = [
            (k, v)
            for k, v in fields
            if re.fullmatch(rb"(?:sha\d+|b2|md5)sums(?:_.*)?", k)
        ]
        return version, sources, sums

    old, before, sums = parts(previous)
    new, after, updated = parts(current)
    if not old or not new or old == new or len(before) != 1 or len(after) != 1:
        return False
    if sums != updated or not any(value and value != b"SKIP" for _, value in sums):
        return False
    key, source = before[0]
    if after != [(key, source.replace(old, new))]:
        return False
    match = re.fullmatch(rb"(?:([^/:?#]+)::)?https://[^/?#]+(/[^?#]*).*", source)
    if not match:
        return False
    name, path = match.groups(b"")
    filename = name or path.rsplit(b"/", 1)[-1]
    # Require a whole version in both the filename and the URL path.
    token = re.compile(rb"(^|[-_/])[vV]?" + re.escape(old) + rb"(?=$|[-_/]|\.(?!\d))")
    if not token.search(filename) or not token.search(path):
        return False

    # Every substitution must be accounted for, including repeated versions.
    return source.count(old) == len(token.findall(name)) + len(token.findall(path))


def refresh(directory: Path) -> bool:
    build = directory / "PKGBUILD"
    originals = (original_bytes(build), original_bytes(directory / ".SRCINFO"))
    payload, previous = originals
    if payload is None:
        raise ValueError(f"PKGBUILD not found: {build}")
    mode = stat.S_IMODE(build.stat().st_mode)
    info = generate_info(directory)
    requested = os.environ.get("usage_refresh_checksums") == "true"
    if requested or (info != previous and release_bump(previous or b"", info)):
        print(f"==> Refreshing checksums for {directory.name}", file=sys.stderr)
        # Keep makepkg in the recipe directory for local patches and cached archives.
        # updpkgsums edits only a disposable copy until both commands succeed.
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".PKGBUILD.sums."
        ) as candidate:
            candidate.write(payload)
            candidate.flush()
            name = Path(candidate.name).name
            subprocess.run(["updpkgsums", name], cwd=directory, check=True)
            info = generate_info(directory, "-p", name)
            payload = Path(candidate.name).read_bytes()
    if (payload, info) == originals:
        check_originals(directory, originals)
        return False
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        (stage / "PKGBUILD").write_bytes(payload)
        (stage / ".SRCINFO").write_bytes(info)
        publish(directory, stage, originals, mode)
    print(f"==> Refreshed .SRCINFO for {directory.name}", file=sys.stderr)
    return True
