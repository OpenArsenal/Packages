# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import prune
from test_repo_records import archive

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


@pytest.mark.parametrize(
    "text,status",
    [
        ("", 0),
        (report([OLD], 1).split("\n\n")[0], 0),
        (report(["../" + OLD], 1), 0),
        (report([OLD, OLD], 2), 0),
        (report([OLD], 2), 0),
        (report([OLD, KEEP + ".sig"], 1), 0),
        (report(["unknown.pkg.tar.zst"], 1), 0),
        (report([OLD], 1), 42),
        ("unexpected\n" + report([OLD], 1), 0),
    ],
)
def test_failed_retention_preserves_entire_batch(tmp_path, monkeypatch, text, status):
    repo = prepare(tmp_path, monkeypatch)
    mock_cache(tmp_path, text, status)
    before = {p.name: p.read_bytes() for p in repo.iterdir()}
    assert prune.main() == 1
    assert {p.name: p.read_bytes() for p in repo.iterdir()} == before


def test_real_paccache_output():
    import shutil

    if not shutil.which("paccache"):
        pytest.skip("pacman-contrib not installed in this distro fixture")
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as root:
        for name in (OLD, KEEP, OLD + ".sig"):
            (Path(root) / name).touch()
        raw = subprocess.check_output(
            ["paccache", "-d", "-v", "-c", root, "-k", "1"],
            env={**os.environ, "LC_ALL": "C"},
        )
        assert set(prune.retention_output(os.fsdecode(raw))) == {OLD, OLD + ".sig"}


@pytest.mark.parametrize("mode", ["escape", "loop", "dangling"])
def test_broken_indexed_chain_aborts_before_selection(tmp_path, monkeypatch, mode):
    repo = prepare(tmp_path, monkeypatch)
    (repo / KEEP).unlink()
    (repo / KEEP).symlink_to("middle")
    (repo / "middle").symlink_to(
        {"escape": "../outside", "loop": KEEP, "dangling": "missing"}[mode]
    )
    monkeypatch.setattr(
        prune.subprocess, "run", lambda *a, **kw: pytest.fail("paccache reached")
    )
    assert prune.main() == 1
    assert (repo / ORPHAN).is_file()


def test_retention_is_advisory_even_for_keep_zero(tmp_path, monkeypatch):
    repo = prepare(tmp_path, monkeypatch)
    mock_cache(tmp_path, report([KEEP, OLD, OLD + ".sig"], 2))
    monkeypatch.setenv("usage_keep", "0")
    assert prune.main() == 0
    assert (repo / KEEP).read_text() == KEEP
    assert not any((repo / n).exists() for n in (OLD, OLD + ".sig", ORPHAN))


def test_inconsistent_signature_listing_aborts(tmp_path, monkeypatch):
    repo = prepare(tmp_path, monkeypatch)
    mock_cache(tmp_path, report([OLD], 1))
    assert prune.main() == 1
    assert all((repo / n).exists() for n in (KEEP, OLD, OLD + ".sig", ORPHAN))


def test_nested_basename_on_native_age_scan(tmp_path, monkeypatch):
    repo = prepare(tmp_path, monkeypatch)
    (repo / "nested").mkdir()
    (repo / "nested" / OLD).touch()
    monkeypatch.setenv("usage_min_atime", "7d")
    mock_cache(tmp_path, report([OLD, OLD + ".sig"], 1))
    assert prune.main() == 1
    assert (repo / OLD).is_file() and (repo / ORPHAN).is_file()


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "unreadable",
        "corrupt",
        "partial",
        "warning",
        "malformed",
        "missing",
        "extra",
        "blank",
        "bad-name",
        "bad-version",
    ],
)
def test_failed_archive_inspection_preserves_valid_candidates(
    tmp_path, monkeypatch, capsys, dry_run, fault
):
    repo = prepare(tmp_path, monkeypatch)
    damaged = repo / "broken-1-1-any.pkg.tar.zst"
    damaged.write_text("not a package")
    if fault == "unreadable":
        damaged.chmod(0)
    mock_cache(tmp_path, report([OLD, OLD + ".sig"], 1))
    native = tmp_path / "pacman"
    native.write_text("""#!/bin/sh
[ "$1:$2" = -Qp:-- ] && [ "$#" = 5 ] || exit 99
shift 2
status=0
for path do
    name=${path##*/}
    if [ "${name%%-*}" != broken ]; then
        echo "${name%%-*} 1-1"
        continue
    fi
    case "$FAULT" in
        unreadable) cat -- "$path" >/dev/null || :; echo "unreadable: $path" >&2; status=1 ;;
        corrupt) echo "corrupt: $path" >&2; status=1 ;;
        partial) echo 'broken 1-1'; echo "failed: $path" >&2; status=42 ;;
        warning) echo 'broken 1-1'; echo "warning: $path" >&2 ;;
        malformed) echo 'invalid metadata here' ;;
        missing) ;;
        extra) printf '%s\n' 'broken 1-1' 'extra 1-1' ;;
        blank) printf '%s\n' 'broken 1-1' '' ;;
        bad-name) echo '../broken 1-1' ;;
        bad-version) echo 'broken 1/1' ;;
    esac
done
exit "$status"
""")
    monkeypatch.setenv("usage_dry_run", str(dry_run).lower())
    monkeypatch.setenv("FAULT", fault)

    def state():
        return {
            p.name: (
                p.lstat().st_ino,
                p.lstat().st_mode,
                p.read_bytes() if p != damaged or fault != "unreadable" else None,
            )
            for p in repo.iterdir()
        }

    before = state()
    try:
        assert prune.main() == 1
        captured = capsys.readouterr()
        assert not captured.out
        assert (
            "did not report one row per archive"
            if fault in ("missing", "extra", "blank")
            else str(tmp_path / "repo" / damaged.name)
        ) in captured.err
        assert state() == before
    finally:
        damaged.chmod(0o600)
    assert damaged.read_text() == "not a package"


@pytest.mark.parametrize(
    "mutation", [None, "replace", "later-batch", "backing", "signature"]
)
def test_batched_inspection_detects_concurrent_changes(
    tmp_path, monkeypatch, capsys, mutation
):
    repo = prepare(tmp_path, monkeypatch)
    mock_cache(tmp_path, report([OLD, OLD + ".sig"], 1))
    for i in range(64):
        (repo / f"stale-{i}-1-1-any.pkg.tar.zst").touch()
    backing = repo / "backing"
    if mutation == "backing":
        (repo / OLD).rename(backing)
        (repo / OLD).symlink_to(backing.name)
    queries = []
    run = subprocess.run

    def inspect(args, **kwargs):
        result = run(args, **kwargs)
        if args[:3] == ["pacman", "-Qp", "--"]:
            queries.append([Path(path) for path in args[3:]])
            if mutation == "replace":
                replacement = tmp_path / "replacement"
                replacement.write_text(ORPHAN)
                replacement.replace(repo / ORPHAN)
            elif mutation == "later-batch" and len(queries) == 2:
                queries[0][0].write_text("changed after earlier batch was checked")
            elif mutation == "backing":
                backing.write_text("changed while inspecting a symlink")
            elif mutation == "signature":
                (repo / (OLD + ".sig")).write_text("changed signature")
        return result

    monkeypatch.setattr(subprocess, "run", inspect)
    if mutation is None:
        monkeypatch.setenv("usage_dry_run", "true")
    before = set(repo.iterdir())
    assert prune.main() == int(mutation is not None)
    assert set(repo.iterdir()) == before
    captured = capsys.readouterr()
    if mutation is None:
        assert list(map(len, queries)) == [64, 2]
        paths = [path for batch in queries for path in batch if path.name != OLD]
        old = next(path for batch in queries for path in batch if path.name == OLD)
        paths += [old, old.with_name(OLD + ".sig")]
        assert captured.out.splitlines() == list(map(str, paths))
    else:
        assert len(queries[0]) == 64
        assert not captured.out and "changed" in captured.err
