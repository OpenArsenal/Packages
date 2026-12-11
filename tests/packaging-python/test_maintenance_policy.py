# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise current update policy, not the retired shell implementation."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/pkg"))
import update
from catalog import recipe_facts
from publication import Archive, newest
from records import Package


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    packages = tmp_path / "packages"
    packages.mkdir()
    commands = tmp_path / "bin"
    commands.mkdir()
    for name in tuple(os.environ):
        if name.startswith("usage_"):
            monkeypatch.delenv(name)
    for name, value in {
        "PACKAGES_DIR": packages,
        "PACKAGES_FILE": tmp_path / "selection",
        "PATH": f"{commands}:{os.environ['PATH']}",
        "REPO_DIR": "",
        "CARCH": "x86_64",
        "TMPDIR": tmp_path,
    }.items():
        monkeypatch.setenv(name, str(value))
    # tempfile may have cached a different directory during earlier tests.
    monkeypatch.setattr(update.tempfile, "tempdir", str(tmp_path))
    return packages, commands


def executable(commands, name, body):
    path = commands / name
    path.write_text("#!/usr/bin/python3 -IB\n" + body)
    path.chmod(0o755)
    return path


def recipe(packages, name, version="1", dependency="", *, git=False):
    path = packages / name
    path.mkdir()
    (path / "PKGBUILD").write_text(f"pkgname={name}\npkgver={version}\npkgrel=1\n")
    (path / ".SRCINFO").write_text(
        f"pkgbase = {name}\npkgver = {version}\npkgrel = 1\npkgname = {name}\n"
        + (f"depends = {dependency}={version}\n" if dependency else "")
    )
    (path / ".nvchecker.toml").write_text(
        f"[{json.dumps(name)}]\n"
        + ('source="git"\nuse_commit=true\n' if git else 'source="github"\n')
    )
    (path / "source.patch").write_text("local source\n")
    return path


def snapshot(directory):
    return {
        path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()
    }


@pytest.mark.parametrize(
    "bad", ["directory", "dangling", "missing-parent", "../outside", "escape"]
)
def test_bad_update_selection_never_checks_packages(
    workspace, tmp_path, monkeypatch, bad
):
    packages, commands = workspace
    demo = recipe(packages, "demo")
    outside = recipe(tmp_path, "outside")
    before = snapshot(demo), snapshot(outside)
    marker = tmp_path / "called"
    executable(
        commands, "pkgctl", f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    )
    if bad == "directory":
        (tmp_path / "selection").mkdir()
    elif bad == "dangling":
        (tmp_path / "selection").symlink_to("absent")
    elif bad == "missing-parent":
        monkeypatch.setenv("PACKAGES_FILE", str(tmp_path / "absent/selection"))
    else:
        (packages / "escape").symlink_to(outside, target_is_directory=True)
        monkeypatch.setenv("usage_package", bad)
    monkeypatch.setenv("usage_apply", "true")
    with pytest.raises(ValueError):
        update.main()
    assert not marker.exists()
    assert (snapshot(demo), snapshot(outside)) == before


def test_update_mise_preserves_multiple_arguments(workspace, tmp_path, monkeypatch):
    packages, commands = workspace
    paths = [recipe(packages, name) for name in ("with spaces", "other")]
    calls = tmp_path / "calls"
    executable(
        commands,
        "pkgctl",
        f"import json, sys\nfrom pathlib import Path\nPath({str(calls)!r}).write_text(json.dumps(sys.argv[1:]))\n",
    )
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "mise.toml").write_text(
        f'[task_config]\nincludes = ["{ROOT}/.mise/tasks"]\n'
        '[vars]\npackaging_state_lock = "maintenance-policy"\n'
    )
    monkeypatch.setenv("MISE_OFFLINE", "true")
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(consumer))
    for scope in ("CONFIG", "CACHE", "STATE", "DATA"):
        monkeypatch.setenv(f"MISE_{scope}_DIR", str(tmp_path / scope))
    result = subprocess.run(
        [
            "mise",
            "run",
            "--skip-tools",
            "pkg:update",
            "--verbose",
            "--",
            "with spaces",
            "other",
        ],
        cwd=consumer,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(calls.read_text()) == [
        "version",
        "check",
        "--verbose",
        *map(str, paths),
    ]


@pytest.mark.parametrize("fault", ["scan", "sort", "ok"])
def test_update_requires_complete_discovery(workspace, monkeypatch, fault, capsys):
    packages, commands = workspace
    demo = recipe(packages, "demo")
    before = snapshot(demo)
    calls = packages.parent / "calls"
    executable(
        commands,
        "pkgctl",
        f"import json, sys\nfrom pathlib import Path\nPath({str(calls)!r}).write_text(json.dumps(sys.argv[1:]))\n",
    )
    executable(
        commands, "makepkg", "raise SystemExit('unexpected metadata generation')\n"
    )
    if fault == "scan":
        scan = os.scandir

        class PartialScan:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def __iter__(self):
                with scan(packages) as entries:
                    yield next(entries)
                raise OSError("partial directory scan")

        monkeypatch.setattr(
            os,
            "scandir",
            lambda path: (
                PartialScan() if path in (packages, str(packages)) else scan(path)
            ),
        )
    elif fault == "sort":

        def failed_sort(_):
            raise OSError("sort failed")

        monkeypatch.setattr(update.locale, "strxfrm", failed_sort)
    if fault == "ok":
        assert update.main() == 0
        assert json.loads(calls.read_text()) == ["version", "check", str(demo)]
    else:
        monkeypatch.setenv("usage_apply", "true")
        with pytest.raises(
            ValueError, match="unable to enumerate nvchecker configurations"
        ):
            update.main()
        assert not calls.exists()
    assert snapshot(demo) == before
    assert not capsys.readouterr().out


@pytest.mark.parametrize("fault", ["fail", "empty", "incomplete", "raced", "ok"])
def test_release_metadata_generation_is_atomic(workspace, monkeypatch, fault, capsys):
    packages, commands = workspace
    demo = recipe(packages, "demo")
    before = snapshot(demo)
    monkeypatch.setenv("usage_apply", "true")
    executable(
        commands,
        "pkgctl",
        f"""import sys
from pathlib import Path
stage = Path(sys.argv[-1])
assert sys.argv[1:3] == ['version', 'upgrade']
assert stage != Path({str(demo)!r}) and (stage/'source.patch').is_file()
(stage/'PKGBUILD').write_text('pkgname=demo\\npkgver=2\\npkgrel=1\\n# generated checksums\\n')
if {fault!r} == 'raced':
    (Path({str(demo)!r})/'PKGBUILD').write_text('user edit\\n')
""",
    )
    generated = {
        "fail": "partial metadata\n",
        "empty": "",
        "incomplete": "pkgbase = demo\npkgver = 2\n",
    }.get(fault, "pkgbase = demo\npkgver = 2\npkgrel = 1\npkgname = demo\n")
    executable(
        commands,
        "makepkg",
        f"import sys\nassert sys.argv[1:] == ['--printsrcinfo']\nprint({generated!r}, end='')\nraise SystemExit({12 if fault == 'fail' else 0})\n",
    )
    status = update.main()
    if fault == "ok":
        assert status == 0
        assert (demo / ".SRCINFO").read_text() == generated
        assert "# generated checksums" in (demo / "PKGBUILD").read_text()
    else:
        assert status == 1
        if fault == "raced":
            before["PKGBUILD"] = b"user edit\n"
            assert "recipe changed during update" in capsys.readouterr().err
        else:
            assert "preserving existing metadata" in capsys.readouterr().err
        assert snapshot(demo) == before
    assert not list(demo.glob(".SRCINFO.tmp.*"))
    assert not list(demo.glob(".PKGBUILD.backup.*"))


def test_recipe_metadata_retry_does_not_reuse_partial_fields(workspace):
    packages, commands = workspace
    demo = recipe(packages, "demo")
    (demo / ".SRCINFO").unlink()
    executable(
        commands,
        "makepkg",
        "print('pkgbase = demo\\npkgver = 1\\ndepends = incomplete>=1')\nraise SystemExit(47)\n",
    )
    with pytest.raises(subprocess.CalledProcessError) as failure:
        recipe_facts(demo, "x86_64")
    assert failure.value.returncode == 47
    executable(
        commands,
        "makepkg",
        "print('pkgbase = demo\\npkgver = 2\\npkgrel = 1\\npkgname = demo\\ndepends = runtime>=1\\nmakedepends = builder\\nprovides = virtual=1\\nprovides_x86_64 = arch-virtual=1')\n",
    )
    facts = recipe_facts(demo, "x86_64")
    assert (facts.pkgbase, facts.version, facts.outputs) == ("demo", "2-1", ("demo",))
    assert tuple(req.raw for req in facts.requires) == ("builder", "runtime>=1")
    assert tuple(req.raw for req in facts.provides) == ("arch-virtual=1", "virtual=1")
    assert not (demo / ".SRCINFO").exists()


@pytest.mark.parametrize(
    ("status", "capture_fails"),
    [(0, True), (2, True), (0, False), (2, False), (7, False)],
)
def test_outdated_list_requires_successful_capture(
    workspace, monkeypatch, capfd, status, capture_fails
):
    packages, commands = workspace
    recipe(packages, "demo")
    monkeypatch.setenv("usage_list_outdated", "true")
    executable(
        commands,
        "pkgctl",
        f"import sys\nprint(' ! demo: upgrade from version 1 to 2', file=sys.stderr)\nraise SystemExit({status})\n",
    )
    if capture_fails:
        executable(
            commands,
            "tee",
            "import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('partial output\\n')\nraise SystemExit(43)\n",
        )
    assert update.main() == (43 if capture_fails else 0 if status in (0, 2) else status)
    output = capfd.readouterr()
    assert output.out == ("demo\n" if not capture_fails and status in (0, 2) else "")
    if capture_fails:
        assert "tee exited 43" in output.err


@pytest.mark.parametrize(
    "case",
    [
        "list",
        "json",
        "apply",
        "git-only",
        "failure-list",
        "incomplete-list",
        "failure-apply",
        "incomplete-apply",
    ],
)
def test_git_and_release_updates_remain_distinct(workspace, monkeypatch, capsys, case):
    packages, commands = workspace
    current = recipe(packages, "current-git", "1.0.r2.gabcdef1", git=True)
    changed = recipe(packages, "changed-git", "1.0.r2.gabcdef1", git=True)
    release = recipe(packages, "release")
    before = [snapshot(path) for path in (current, changed, release)]
    calls = packages.parent / "upgraded"
    executable(
        commands,
        "pkgctl",
        f"""import json, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == 'version'
if args[1] == 'upgrade':
    path = Path(args[-1])
    assert path.name == 'release' and path != Path({str(release)!r})
    Path({str(calls)!r}).write_text(path.name)
    (path/'PKGBUILD').write_text('pkgname=release\\npkgver=2\\npkgrel=1\\n')
else:
    assert args[1:4] == ['check', '--verbose', '--json']
    rows = []
    for raw in args[4:]:
        name = Path(raw).name
        local, remote, outdated = ('1', '2', True) if name == 'release' else ('1.0.r2.gabcdef1', ('abcdef1' if name == 'current-git' else '0123456') + '0'*33, name == 'current-git')
        failure = {case!r}.startswith('failure') and name == 'changed-git'
        rows.append(dict(pkgbase=name, local_version=local, upstream_version=None if failure else remote, status='failure' if failure else 'success', message='failed' if failure else None, out_of_date=outdated))
    print(json.dumps(rows[:-1] if {case!r}.startswith('incomplete') else rows))
""",
    )
    executable(
        commands,
        "makepkg",
        "print('pkgbase = release\\npkgver = 2\\npkgrel = 1\\npkgname = release')\n",
    )
    if case == "json":
        monkeypatch.setenv("usage_json", "true")
        monkeypatch.setenv("usage_verbose", "true")
    elif case.endswith("list"):
        monkeypatch.setenv("usage_list_outdated", "true")
    else:
        monkeypatch.setenv("usage_apply", "true")
        if case == "git-only":
            monkeypatch.setenv("usage_package", "changed-git")
    failed = case.startswith(("failure", "incomplete"))
    assert update.main() == int(failed)
    output = capsys.readouterr()
    if case == "list":
        assert output.out.splitlines() == ["changed-git", "release"]
    elif case == "json":
        assert {
            row["pkgbase"]: row["out_of_date"] for row in json.loads(output.out)
        } == {"changed-git": True, "current-git": False, "release": True}
    elif case in ("apply", "git-only"):
        assert "mise run pkg:build changed-git --force" in output.out
    elif case.endswith("list"):
        assert not output.out
    assert snapshot(current) == before[0] and snapshot(changed) == before[1]
    if case == "apply":
        assert calls.read_text() == "release"
        assert "pkgver = 2" in (release / ".SRCINFO").read_text()
    else:
        assert not calls.exists() and snapshot(release) == before[2]


def test_blocked_release_does_not_prevent_independent_updates(
    workspace, monkeypatch, capsys
):
    packages, commands = workspace
    blocked = recipe(packages, "blocked", dependency="ollama")
    recipe(packages, "independent")
    recipe(packages, "ready", dependency="available")
    recipe(packages, "local-consumer", dependency="local-base")
    recipe(packages, "local-base", "2")
    before = snapshot(blocked)
    monkeypatch.setenv("usage_apply", "true")
    monkeypatch.setenv("usage_package", "blocked independent ready local-consumer")
    executable(
        commands,
        "pkgctl",
        f"""import sys
from pathlib import Path
stage = Path(sys.argv[-1])
assert sys.argv[1:3] == ['version', 'upgrade']
assert stage != Path({str(packages)!r})/stage.name and (stage/'source.patch').is_file()
path = stage/'PKGBUILD'
path.write_text(path.read_text().replace('pkgver=1', 'pkgver=2') + '# generated checksums\\n')
""",
    )
    executable(
        commands,
        "makepkg",
        """from pathlib import Path
print(Path('.SRCINFO').read_text().replace('pkgver = 1', 'pkgver = 2').replace('=1', '=2'), end='')
""",
    )
    checked = []
    available = {"available=2"}

    def inspect(raw):
        checked.append(raw)
        return raw in available

    monkeypatch.setattr(update, "inspect_target", inspect)
    assert update.main() == 0
    assert snapshot(blocked) == before
    assert (
        "Deferred blocked: exact dependency unavailable: ollama=2"
        in capsys.readouterr().err
    )
    assert checked == ["ollama=2", "available=2", "local-base=2"]
    for name in ("independent", "ready", "local-consumer"):
        assert "# generated checksums" in (packages / name / "PKGBUILD").read_text()
        assert "pkgver = 2" in (packages / name / ".SRCINFO").read_text()
    available.add("ollama=2")
    monkeypatch.setenv("usage_package", "blocked")
    assert update.main() == 0
    assert "depends = ollama=2" in (blocked / ".SRCINFO").read_text()
    assert "pkgver=2" in (blocked / "PKGBUILD").read_text()


@pytest.mark.parametrize("fault", ["error", "malformed", "ok"])
def test_archive_and_published_index_comparison_is_fail_closed(monkeypatch, fault):
    def compare(left, right):
        if fault == "error":
            raise OSError("failed comparison")
        return "invalid" if fault == "malformed" else (left > right) - (left < right)

    archives = (Archive("old", "demo", "1"), Archive("new", "demo", "2"))
    monkeypatch.setattr(
        update,
        "read_packages",
        lambda _: (Package("demo", "1", None, ()), Package("demo", "2", None, ())),
    )
    order = update.version_order
    monkeypatch.setattr(
        update, "version_order", lambda left, right: order(left, right, compare)
    )
    if fault == "ok":
        assert newest(archives, compare) == ("new",)
        assert update.published_versions("db") == {"demo": ["2"]}
    else:
        with pytest.raises((OSError, ValueError)):
            newest(archives, compare)
        with pytest.raises(ValueError):
            update.published_versions("db")
