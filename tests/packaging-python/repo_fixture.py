# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive creation and disposable retention command fixtures."""

import io
import tarfile

ONE = b"%NAME%\none\n\n%VERSION%\n1\n\n%PROVIDES%\nplain\nvirtual=2\n"


def archive(path, members, mode="w"):
    with tarfile.open(path, mode) as stream:
        for name, data in members:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            stream.addfile(member, io.BytesIO(data))


KEEP = "demo-1-1-any.pkg.tar.zst"
OLD = "demo-0-1-any.pkg.tar.zst"
ORPHAN = "orphan-1-1-any.pkg.tar.zst"


def prepare(tmp_path, monkeypatch):
    repo = tmp_path / "real repo"
    repo.mkdir()
    alias = tmp_path / "repo"
    alias.symlink_to(repo)
    for name in (KEEP, OLD, ORPHAN, OLD + ".sig"):
        (repo / name).write_text(name)
    db = repo / "repo.db"
    data = f"%NAME%\ndemo\n%VERSION%\n1-1\n%FILENAME%\n{KEEP}\n".encode()
    archive(db, [("demo/desc", data)])
    pacman = tmp_path / "pacman"
    pacman.write_text("""#!/bin/sh
[ "$1:$2" = -Qp:-- ] || exit 2
shift 2
for path do
    name=${path##*/}
    echo "${name%%-*} 1-1"
done
""")
    pacman.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin")
    monkeypatch.setenv("REPO_DIR", str(alias))
    monkeypatch.setenv("REPO_DB", str(db))
    monkeypatch.setenv("usage_keep", "1")
    return repo


def report(names, count):
    return (
        "==> Candidate packages:\n"
        + "\n".join(names)
        + f"\n\n==> finished dry run: {count} candidates (disk space saved: 1 KiB)\n"
    )


def mock_cache(tmp_path, text, status=0):
    program = tmp_path / "paccache"
    (tmp_path / "output").write_text(text)
    program.write_text(f'#!/bin/sh\ncat "{tmp_path}/output"\nexit {status}\n')
    program.chmod(0o755)
