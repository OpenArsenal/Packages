# SPDX-FileCopyrightText: 2026 OpenArsenal contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression cases formerly exercised only against the Bash repository workers."""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".mise/lib/repo"))
import host
import prune
import publication
import pytest
import reconcile
from repo_fixture import KEEP, OLD, ORPHAN, archive, mock_cache, prepare, report


@pytest.fixture
def repository(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("usage_"):
            monkeypatch.delenv(key)
    repo = prepare(tmp_path, monkeypatch)
    # prepare uses the configured directory symlink, including for mutations.
    monkeypatch.setenv("REPO_NAME", "demo")
    (repo / (ORPHAN + ".sig")).write_text("orphan signature")
    return repo


def record(name="demo", filename=KEEP):
    return f"%NAME%\n{name}\n%VERSION%\n1-1\n%FILENAME%\n{filename}\n".encode()


@pytest.mark.parametrize(
    "fault", ["missing", "empty", "incomplete", "balanced", "duplicate", "no-filename"]
)
def test_invalid_index_precedes_pruning(repository, monkeypatch, fault):
    db = repository / "repo.db"
    records = [("demo/desc", record())]
    if fault == "missing":
        db.unlink()
    else:
        members = {
            "empty": [],
            "incomplete": records + [("other/desc", b"%NAME%\nother\n")],
            "balanced": [
                ("demo/desc", record() + record("other", OLD)),
                ("other/files", b""),
            ],
            "duplicate": records + [("other/desc", record("other"))],
            "no-filename": [("demo/desc", b"%NAME%\ndemo\n%VERSION%\n1-1\n")],
        }
        archive(db, members[fault])
    before = {p.name: p.read_bytes() for p in repository.iterdir()}
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: pytest.fail("native mutation or selection reached"),
    )
    assert prune.main() == 1
    assert {p.name: p.read_bytes() for p in repository.iterdir()} == before


@pytest.mark.parametrize("task", ["prune", "clean"])
@pytest.mark.parametrize("partial", [False, True])
def test_failed_database_producer(repository, tmp_path, monkeypatch, task, partial):
    recipe = tmp_path / "recipes/demo"
    recipe.mkdir(parents=True)
    (recipe / "PKGBUILD").touch()
    (recipe / ".SRCINFO").write_text("pkgname = demo\n")
    monkeypatch.setenv("PACKAGES_DIR", str(recipe.parent))
    binary = tmp_path / "bsdtar"
    output = 'cat "$REPO_DB"' if partial else "true"
    binary.write_text(f"#!/bin/sh\n{output}\nexit 42\n")
    binary.chmod(0o755)
    before = {p.name: p.read_bytes() for p in repository.iterdir()}
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: pytest.fail("native mutation or selection reached"),
    )
    assert (prune.main() if task == "prune" else reconcile.main()) == 1
    assert {p.name: p.read_bytes() for p in repository.iterdir()} == before


@pytest.mark.parametrize("worker", ["prune", "update", "named-update"])
def test_failed_directory_scan(repository, monkeypatch, worker):
    if worker == "named-update":
        monkeypatch.setenv("usage_package", "demo")
    before = {p.name: p.read_bytes() for p in repository.iterdir()}
    with monkeypatch.context() as patch:

        def failed_scan(path):
            raise OSError(f"directory read failed: {path}")

        patch.setattr(os, "listdir", failed_scan)
        patch.setattr(
            subprocess, "run", lambda *a, **kw: pytest.fail("native command reached")
        )
        assert (prune.main() if worker == "prune" else publication.main()) == 1
    assert {p.name: p.read_bytes() for p in repository.iterdir()} == before


@pytest.mark.parametrize("selector", ["", "demo"])
@pytest.mark.parametrize("fault", ["sort", "metadata-status", "metadata-row"])
def test_publication_aborts_before_write(
    repository, tmp_path, monkeypatch, selector, fault
):
    monkeypatch.setenv("usage_package", selector)
    if fault == "sort":
        binary = tmp_path / "sort"
        binary.write_text(
            '#!/bin/sh\nIFS= read -r first\nprintf "%s\\n" "$first"\nexit 47\n'
        )
    else:
        binary = tmp_path / "pacman"
        binary.write_text(
            "#!/bin/sh\necho 'demo 1-1'\n"
            + ("exit 45\n" if fault == "metadata-status" else "echo malformed\n")
        )
    binary.chmod(0o755)
    db = repository / "repo.db"
    original = db.read_bytes()
    monkeypatch.setattr(
        publication, "native_write", lambda *a: pytest.fail("publication reached")
    )
    assert publication.main() == 1
    assert db.read_bytes() == original


@pytest.mark.parametrize("selector", ["", "demo"])
def test_update_publishes_newest_version(repository, tmp_path, monkeypatch, selector):
    monkeypatch.setenv("usage_package", selector)
    binary = tmp_path / "pacman"
    binary.write_text("""#!/bin/sh
[ "$1:$2" = -Qp:-- ] || exit 2
shift 2
for path do
    case "${path##*/}" in
        demo-0-*) echo 'demo 0-1' ;;
        demo-1-*) echo 'demo 1-1' ;;
        orphan-*) echo 'orphan 1-1' ;;
        *) exit 2 ;;
    esac
done
""")
    calls = []
    monkeypatch.setattr(
        publication, "native_write", lambda *args: calls.append(args) or 0
    )
    expected = [str(repository / KEEP)]
    if not selector:
        expected.append(str(repository / ORPHAN))
    assert publication.main() == 0
    assert calls == [("repo-add", str(repository / "repo.db"), tuple(expected), [])]


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("location", ["outside", "escaping", "nested", "inbound"])
def test_unserved_archives_never_published(
    repository, tmp_path, monkeypatch, capsys, dry_run, location
):
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / KEEP
    external.write_text("outside archive")
    nested = repository / "staging"
    nested.mkdir()
    (nested / KEEP).touch()
    escaped = repository / "demo-link-1-1-any.pkg.tar.zst"
    escaped.symlink_to(external)
    inbound = outside / "demo-link-1-1-any.pkg.tar.zst"
    inbound.symlink_to(repository / KEEP)
    path = {
        "outside": external,
        "escaping": escaped,
        "nested": nested / KEEP,
        "inbound": inbound,
    }[location]
    monkeypatch.setenv("usage_package", str(path))
    monkeypatch.setenv("usage_dry_run", str(dry_run).lower())
    db = repository / "repo.db"
    before = db.read_bytes()
    monkeypatch.setattr(
        publication, "native_write", lambda *a: pytest.fail("publication reached")
    )
    assert publication.main() == 1
    result = capsys.readouterr()
    assert not result.out and "copy the archive into" in result.err
    assert db.read_bytes() == before


@pytest.mark.parametrize("tool", ["repo-add", "repo-remove"])
@pytest.mark.parametrize("modern", [False, True])
@pytest.mark.parametrize("status", [0, 42])
def test_native_write_wait_flag_and_status(monkeypatch, tool, modern, status):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args == [tool, "--help"]:
            return subprocess.CompletedProcess(
                args, 0, b"--wait-for-lock" if modern else b"", b""
            )
        return subprocess.CompletedProcess(args, status)

    monkeypatch.setattr(subprocess, "run", run)
    assert publication.native_write(tool, "db", ["target"]) == status
    assert calls == [
        [tool, "--help"],
        [tool, *(["--wait-for-lock"] if modern else []), "db", "target"],
    ]


@pytest.mark.parametrize("fault", ["missing", "empty", "no-outputs"])
def test_cleanup_requires_recipes(repository, tmp_path, monkeypatch, fault):
    sources = tmp_path / "recipes"
    if fault != "missing":
        sources.mkdir()
    if fault == "no-outputs":
        recipe = sources / "demo"
        recipe.mkdir()
        (recipe / "PKGBUILD").touch()
        (recipe / ".SRCINFO").write_text("pkgbase = demo\n")
    monkeypatch.setenv("PACKAGES_DIR", str(sources))
    monkeypatch.setattr(
        reconcile, "native_write", lambda *a: pytest.fail("cleanup reached")
    )
    before = (repository / "repo.db").read_bytes()
    assert reconcile.main() == 1
    assert (repository / "repo.db").read_bytes() == before


def test_publish_alias_then_prune(repository, tmp_path, monkeypatch):
    alias = repository / "demo-alias-1-1-any.pkg.tar.zst"
    hop = repository / "demo-middle-1-1-any.pkg.tar.zst"
    hop.symlink_to(KEEP)
    alias.symlink_to(hop.name)
    signature = repository / (KEEP + ".sig")
    signature.write_text("indexed signature")
    before = (repository / KEEP).read_bytes()
    db = repository / "repo.db"

    def publish(tool, database, targets, flags):
        assert tool == "repo-add" and Path(database) == db
        assert targets == (str(alias),)
        archive(db, [("demo/desc", record(filename=alias.name))])
        return 0

    monkeypatch.setattr(publication, "native_write", publish)
    monkeypatch.setenv("usage_package", str(alias))
    assert publication.main() == 0
    monkeypatch.setenv("usage_keep", "0")
    mock_cache(tmp_path, report([KEEP, KEEP + ".sig", hop.name, OLD, OLD + ".sig"], 3))
    assert prune.main() == 0
    assert alias.is_symlink() and hop.is_symlink()
    assert alias.read_bytes() == before and signature.read_text() == "indexed signature"
    assert not any(
        (repository / name).exists()
        for name in (OLD, OLD + ".sig", ORPHAN, ORPHAN + ".sig")
    )


def test_refresh_rejects_path_repository(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda *a: pytest.fail("DBPath read for unsafe name"),
    )
    with pytest.raises(ValueError, match="invalid pacman repository name"):
        host.refresh("../demo")


@pytest.mark.parametrize("status", [0, 42])
def test_refresh_normalizes_dbpath_and_propagates_sync_failure(
    tmp_path, monkeypatch, status
):
    calls = []
    db = tmp_path / "db"
    db.mkdir()
    monkeypatch.setattr(
        subprocess, "check_output", lambda args: os.fsencode(f"{db}/../db///\n")
    )

    def root_command(*args):
        calls.append(args)
        return status if args[0] == "pacman" else 0

    monkeypatch.setattr(host, "root_command", root_command)
    if status:
        with pytest.raises(ValueError, match="failed to refresh"):
            host.refresh("demo")
    else:
        assert host.refresh("demo") == 0
    assert calls == [
        (
            "rm",
            "-f",
            "--",
            *(
                db / "sync" / f"demo.{suffix}"
                for suffix in ("db", "db.sig", "files", "files.sig")
            ),
        ),
        ("pacman", "-Sy", "--noconfirm"),
    ]
