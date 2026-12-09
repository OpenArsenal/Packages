# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import publication


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "stale",
        "ambiguous",
        "outside",
        "no-marker",
        "wrong-output",
        "partial-native",
        "partial-recipe",
    ],
)
def test_build_publishes_only_complete_fresh_split(tmp_path, monkeypatch, fault):
    repo = tmp_path / "repo"
    repo.mkdir()
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    info = recipe / ".SRCINFO"
    info.write_text("pkgname = one\npkgname = one-extra\n")
    marker = tmp_path / "marker"
    marker.touch()
    os.utime(marker, ns=(10**9, 10**9))
    paths = [repo / f"{name}-2-1-any.pkg.tar.gz" for name in ("one", "one-extra")]
    for path in paths:
        path.touch()
    old = repo / "one-9-1-any.pkg.tar.gz"
    old.touch()
    os.utime(old, ns=(1, 1))
    if fault == "stale":
        os.utime(paths[1], ns=(10**9, 10**9))
    elif fault == "ambiguous":
        (repo / "one-extra-0-1-any.pkg.tar.gz").touch()
    elif fault == "outside":
        external = tmp_path / "outside"
        paths[1].rename(external)
        paths[1].symlink_to(external)
    elif fault == "no-marker":
        marker.unlink()
    elif fault == "partial-recipe":
        info.unlink()
        makepkg = tmp_path / "makepkg"
        makepkg.write_text("#!/bin/sh\necho 'pkgname = one'\nexit 42\n")
        makepkg.chmod(0o755)
    binfile = tmp_path / "pacman"
    binfile.write_text("""#!/bin/sh
[ "$1:$2" = -Qp:-- ] || exit 2
shift 2
printf '%s\n' "$*" >>"$QUERY_LOG"
for path do
    name=${path##*/}
    name=${name%-*-*-*.pkg.tar.gz}
    if [ "$FAULT" = wrong-output ] && [ "$name" = one-extra ]; then name=unrelated; fi
    echo "$name 2-1"
    [ "$FAULT:$name" != partial-native:one-extra ] || exit 42
done
""")
    binfile.chmod(0o755)
    query_log = tmp_path / "queries"
    monkeypatch.setenv("QUERY_LOG", str(query_log))
    monkeypatch.setenv("FAULT", fault)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin")
    scans = []
    listdir = os.listdir

    def scan(path):
        if path == repo:
            scans.append(path)
        return listdir(path)

    monkeypatch.setattr(os, "listdir", scan)
    calls = []
    monkeypatch.setattr(
        publication, "native_write", lambda *args: calls.append(args) or 0
    )
    if fault == "ok":
        assert publication.publish_build(repo, "db", recipe, marker) == 0
        assert calls == [("repo-add", "db", list(map(str, paths)))]
        assert scans == [repo]
        assert query_log.read_text().splitlines() == [
            " ".join(map(str, [paths[0], old, paths[1]]))
        ]
    else:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            publication.publish_build(repo, "db", recipe, marker)
        assert calls == []


@pytest.mark.parametrize("selector", ["", "demo", "demo-*.pkg.tar.gz"])
def test_update_inspects_once_and_keeps_version_order(
    tmp_path, monkeypatch, capsys, selector
):
    rows = {
        "demo-10-1-any.pkg.tar.gz": "demo 10-1",
        "demo-2-1-x86_64.pkg.tar.gz": "demo 1:2-1",
        "demo-2-1-any.pkg.tar.gz": "demo 1:2-1",
        "demo-extra-1-1-any.pkg.tar.gz": "demo-extra 1-1",
    }
    for name in rows:
        (tmp_path / name).touch()
    queries = []
    run = subprocess.run

    def pacman(args, **kwargs):
        if args[:3] != ["pacman", "-Qp", "--"]:
            return run(args, **kwargs)
        names = [Path(path).name for path in args[3:]]
        queries.append(names)
        return subprocess.CompletedProcess(
            args, 0, "".join(f"{rows[name]}\n" for name in names).encode(), b""
        )

    monkeypatch.setattr(subprocess, "run", pacman)
    monkeypatch.setenv("usage_package", selector)
    monkeypatch.setenv("usage_dry_run", "true")
    assert publication.update(tmp_path, str(tmp_path / "db")) == 0
    assert len(queries) == 1
    assert sorted(queries[0]) == sorted(rows)
    expected = [tmp_path / "demo-2-1-any.pkg.tar.gz"]
    if selector != "demo":
        expected.append(tmp_path / "demo-extra-1-1-any.pkg.tar.gz")
    assert capsys.readouterr().out.splitlines() == list(map(str, expected))


@pytest.mark.parametrize(
    "status,stdout",
    [
        (42, b"demo 1-1\ndemo 2-1\n"),
        (0, b"demo 1-1\n"),
        (0, b"demo 1-1\ndemo 2-1\nextra 3-1\n"),
        (0, b"demo 1-1\nmalformed\n"),
    ],
)
def test_update_rejects_invalid_query_batch(
    tmp_path, monkeypatch, capsys, status, stdout
):
    for version in (1, 2):
        (tmp_path / f"demo-{version}-1-any.pkg.tar.gz").touch()
    monkeypatch.setenv("usage_package", "demo")
    monkeypatch.setenv("usage_dry_run", "true")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **_: subprocess.CompletedProcess(args, status, stdout, b""),
    )
    with pytest.raises(ValueError, match="metadata|inspect matching archive"):
        publication.update(tmp_path, str(tmp_path / "db"))
    assert capsys.readouterr().out == ""


def test_strict_inspection_survives_argument_limit_split(monkeypatch):
    calls = []

    def pacman(args, **kwargs):
        paths = tuple(args[3:])
        calls.append(paths)
        if len(paths) > 1:
            raise OSError(errno.E2BIG, "argument list too long")
        stderr = b"native warning\n" if paths == ("second",) else b""
        return subprocess.CompletedProcess(args, 0, b"demo 1-1\n", stderr)

    monkeypatch.setattr(subprocess, "run", pacman)
    archives = publication.inspect_archives(("first", "second"), strict=True)
    with pytest.raises(ValueError, match="read package metadata: second"):
        next(archives)
    assert calls == [("first", "second"), ("first",), ("second",)]
