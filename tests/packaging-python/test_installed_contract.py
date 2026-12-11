# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent Bash behavior and candidate replay on isolated consumer inputs."""

import io
import json
import os
import pty
import shutil
import signal
import subprocess
import tarfile
import time
from pathlib import Path

import pyalpm
import pytest

ROOT = Path(__file__).resolve().parents[2]
ORACLE = ROOT / "tests/fixtures/installed-bash"


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    # Absolute paths through a checkout and selection containing spaces.
    root = tmp_path / "consumer checkout"
    sources, bin_dir = root / "recipes", root / "bin"
    sources.mkdir(parents=True)
    bin_dir.mkdir()
    for tool in ("pacman", "pacman-conf", "nvchecker", "timeout", "vercmp", "jq"):
        (bin_dir / tool).symlink_to(ORACLE / "mock-command")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("FIXTURE", str(root))
    monkeypatch.setenv("PKGBUILDS_ROOT", str(root))
    monkeypatch.setenv("PACKAGES_DIR", str(sources))
    monkeypatch.setenv("PACKAGES_FILE", str(root / "saved selection"))
    monkeypatch.setenv("REPO_NAME", "fixture")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return root


def recipe(root, directory, base, outputs, lines=None, *, status=0, config=None):
    path = root / "recipes" / directory
    path.mkdir()
    (path / "PKGBUILD").touch()
    (path / ".SRCINFO").write_text(
        f"pkgbase = {base}\n" + "".join(f"\tpkgname = {name}\n" for name in outputs)
    )
    if lines is not None:
        (path / ".nvchecker.toml").write_text(
            config if config is not None else f'[{base}]\nsource = "fixture"\n'
        )
        (path / "log").write_text("\n".join(lines) + "\n")
        (path / "status").write_text(str(status))
    return path


def local_descriptor(dbpath, name, version, packager="Fixture Packager"):
    descriptor = dbpath / "local" / f"{name}-{version}" / "desc"
    descriptor.parent.mkdir(parents=True, exist_ok=True)
    descriptor.write_text(
        f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%PACKAGER%\n{packager}\n\n"
    )
    return descriptor


def event(name, version):
    return json.dumps({"event": "updated", "name": name, "version": version})


def command(path):
    return ["bash", path] if b"bash" in path.read_bytes().splitlines()[0] else [path]


def run(task, root, checkout=ORACLE, *, script=None, **env):
    (root / "trace").unlink(missing_ok=True)
    proc = subprocess.run(
        command(script or checkout / ".mise/tasks" / task),
        cwd=root,
        env={**os.environ, **env},
        capture_output=True,
        check=False,
        timeout=15,
    )
    trace = root / "trace"
    calls = (
        [json.loads(line) for line in trace.read_text().splitlines()]
        if trace.exists()
        else []
    )
    return (proc.returncode, proc.stdout, proc.stderr), calls


def checker_fixture(root):
    split = recipe(
        root,
        "a split",
        "base",
        ("alpha", "beta", "beta", "missing"),
        [
            "invalid json",
            "true",
            '["updated"]',
            event("beta", 3),
            event("beta", "9"),
            event("base", "v2.0"),
            event("other", "99"),
        ],
        config='[__config__]\nnewver = "do-not-write"\n[base]\nsource = "fixture"\n',
    )
    recipe(root, "b", "git", ("git",), [event("other", "F" * 40)])
    recipe(root, "c", "nccl", ("nccl-cuda12",), [event("nccl", "v2.0-17")])
    recipe(root, "d", "skip", ("skip",))
    recipe(
        root,
        "e",
        "bad",
        ("bad",),
        [
            '{"level":"error","event":"z token-secret"}',
            '{"level":"error","event":"a"}',
            '{"level":"error","event":"a"}',
        ],
        status=7,
    )
    recipe(root, "f", "timeout", ("timeout",), ["rate limit"], status=137)
    untouched = recipe(
        root,
        "g",
        "state",
        ("state",),
        [event("state", "2")],
        config='[__config__]\n"newver" = "do-not-write"\n[state]\nsource = "fixture"\n',
    )
    (root / "installed").write_text(
        "alpha 3:1.0-1\nbeta 1-1\ngit 1.r8.gabcdef1-2\nnccl-cuda12 2.0-1\n"
        "skip 1-1\nbad 1-1\ntimeout 1-1\nstate 1-1\nforeign 5-1\n"
    )
    return split, untouched


REPORT = b"""Checked 9 installed local package(s).

Outdated (1):
  alpha: 3:1.0-1 -> v2.0

Different-commit (1):
  git: 1.r8.gabcdef1-2 -> FFFFFFFFFFFF

Current: 1

Skipped (1):
  skip: no nvchecker config

Warnings (5):
  beta: no unambiguous upstream version returned
  beta: no unambiguous upstream version returned
  bad: a; z [REDACTED]
  timeout: upstream timed out after 30s
  state: unable to make nvchecker config read-only
"""


@pytest.mark.parametrize("strict", ["false", "true"])
def test_checker_bash_contract(consumer, strict):
    split, untouched = checker_fixture(consumer)
    result, calls = run(
        "check-installed", consumer, usage_strict=strict, GITHUB_TOKEN="token-secret"
    )
    assert result == (int(strict == "true"), REPORT, b"")
    assert calls[0] == ["pacman", ["-Q"], str(consumer)]
    timeouts = [(args, cwd) for tool, args, cwd in calls if tool == "timeout"]
    assert [Path(cwd).name for _, cwd in timeouts] == ["a split", "b", "c", "e", "f"]
    assert all(
        args[:3] == ["--kill-after=1s", "30s", "nvchecker"] for args, _ in timeouts
    )
    assert "newver" in (split / ".nvchecker.toml").read_text()
    assert "newver" in (untouched / ".nvchecker.toml").read_text()
    assert not list(consumer.rglob("do-not-write"))


@pytest.mark.parametrize(
    "case", ["preview", "apply", "empty", "empty-apply", "invalid", "partial", "race"]
)
def test_selection_bash_contract(consumer, case):
    recipe(consumer, "a split", "base", ("shared", "unique"))
    recipe(consumer, "shared", "shared", ("shared",))
    recipe(consumer, "z unrelated", "fake", ("fake",))
    (consumer / "installed").write_text("shared 1-1\nunique 1-1\n")
    sync = {
        "empty": "fixture other 1-1\n",
        "empty-apply": "fixture other 1-1\n",
        "invalid": "fixture shared\n",
    }
    (consumer / "sync").write_text(
        sync.get(case, "fixture shared 8-1\nfixture unique 9-1\n")
    )
    saved = consumer / "saved selection"
    saved.write_bytes(b"# original\n")
    saved.chmod(0o640)
    result, calls = run(
        "pkg/select-installed",
        consumer,
        usage_dry_run="true" if case in ("preview", "empty") else "false",
        SYNC_STATUS="37" if case == "partial" else "0",
        FAIL_INFO="fixture/unique" if case == "race" else "",
    )
    assert calls[0] == ["pacman", ["-Sl", "--", "fixture"], str(consumer)]
    before = (saved.read_bytes(), saved.stat().st_mode)
    saved.write_bytes(b"# original\n")
    saved.chmod(0o640)
    for name in ("shared", "unique"):
        local_descriptor(consumer / "fixture db", name, "1-1")
    corrected, _ = run(
        "pkg/select-installed",
        consumer,
        ROOT,
        usage_dry_run="true" if case in ("preview", "empty") else "false",
        SYNC_STATUS="37" if case == "partial" else "0",
        FAIL_INFO="fixture/unique" if case == "race" else "",
    )
    if case == "race":
        assert corrected == (
            1,
            b"",
            b"error: unable to read repository package metadata: fixture/shared, fixture/unique\n",
        )
    else:
        assert corrected == result
    assert (saved.read_bytes(), saved.stat().st_mode) == before
    match case:
        case "apply" | "empty-apply":
            count = int(case == "apply")
            assert result == (0, f"Wrote {count} package(s) to {saved}\n".encode(), b"")
            assert saved.read_bytes() == (b"a split\n" if count else b"")
            assert saved.stat().st_mode & 0o777 == 0o600
            return
        case "preview":
            assert result == (0, b"a split\n", b"")
        case "empty":
            assert result == (0, b"\n", b"")
        case "invalid":
            assert result == (
                1,
                b"",
                b"error: invalid pacman repository listing: fixture\n",
            )
        case "partial":
            assert result == (
                1,
                b"",
                (
                    b"error: pacman repository unavailable: fixture\n"
                    b"       configure and refresh the repository before selecting installed packages\n"
                ),
            )
        case "race":
            assert result == (
                1,
                b"",
                b"error: unable to read repository package metadata: fixture/unique\n",
            )
    assert saved.read_bytes() == b"# original\n"
    assert saved.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    ("mode", "case"),
    [
        (mode, case)
        for mode in ("-Qi", "-Si")
        for case in (
            "reordered",
            "incomplete",
            "duplicate",
            "wrong-name",
            "wrong-version",
            "duplicate-field",
            "truncated",
            "no-packager",
            "missing-target",
        )
    ]
    + [("-Si", "wrong-repo")],
)
def test_selection_metadata_batches(consumer, mode, case):
    for name in ("alpha", "beta"):
        recipe(consumer, name, name, (name,))
        local_descriptor(consumer / "fixture db", name, "1-1")
    (consumer / "installed").write_text("alpha 1-1\nbeta 1-1\n")
    (consumer / "sync").write_text("fixture alpha 2-1\nfixture beta 2-1\n")
    saved = consumer / "saved selection"
    saved.write_bytes(b"# original\n")
    saved.chmod(0o640)
    sync = mode == "-Si"
    repo, version = ("Repository : fixture\n", "2-1") if sync else ("", "1-1")
    alpha = f"{repo}Name : alpha\nVersion : {version}\nPackager : Fixture Packager\n\n"
    beta = (
        f"{repo}Name : beta\nVersion : {version}\n"
        "Optional Deps : one: reason\n                two: another reason\n"
        "Packager : Different Packager\n\n"
    )
    output = {
        "reordered": beta + alpha,
        "incomplete": alpha,
        "duplicate": alpha + alpha,
        "wrong-name": alpha + beta.replace("Name : beta", "Name : unexpected"),
        "wrong-version": alpha + beta.replace(f"Version : {version}", "Version : 9-1"),
        "duplicate-field": alpha
        + beta.replace("Packager :", "Packager : Other\nPackager :"),
        "truncated": alpha + beta[:-1],
        "no-packager": alpha + beta.replace("Different Packager", "None"),
        "wrong-repo": alpha
        + beta.replace("Repository : fixture", "Repository : earlier"),
    }
    if case != "missing-target":
        (consumer / f"info{mode}").write_text(output[case])
    result, calls = run(
        "pkg/select-installed",
        consumer,
        ROOT,
        usage_dry_run="false",
        FAIL_INFO=("fixture/beta" if sync else "beta")
        if case == "missing-target"
        else "",
    )
    expected = [["-Qi", "--", "alpha", "beta"]]
    if sync or case == "reordered":
        expected.append(["-Si", "--", "fixture/alpha", "fixture/beta"])
    assert [
        args
        for tool, args, _ in calls
        if tool == "pacman" and args[0] in {"-Qi", "-Si"}
    ] == expected
    if case == "reordered":
        assert result == (0, f"Wrote 1 package(s) to {saved}\n".encode(), b"")
        assert saved.read_bytes() == b"alpha\n"
    else:
        assert result[0] == 1 and result[1] == b""
        assert (
            b"repository" if sync else b"installed"
        ) + b" package metadata" in result[2]
        assert saved.read_bytes() == b"# original\n"
        assert saved.stat().st_mode & 0o777 == 0o640
    assert list(consumer.glob("saved selection.*")) == []


def test_failed_later_selection_batch_preserves_saved_file(consumer):
    names = [f"pkg-{i:03d}" for i in range(65)]
    recipe(consumer, "split", "split", names)
    for name in names:
        local_descriptor(consumer / "fixture db", name, "1-1")
    (consumer / "installed").write_text("".join(f"{name} 1-1\n" for name in names))
    (consumer / "sync").write_text("".join(f"fixture {name} 2-1\n" for name in names))
    saved = consumer / "saved selection"
    saved.write_bytes(b"# original\n")
    saved.chmod(0o640)

    result, calls = run(
        "pkg/select-installed", consumer, ROOT, FAIL_INFO="fixture/pkg-064"
    )

    assert [
        (args[0], len(args) - 2)
        for tool, args, _ in calls
        if tool == "pacman" and args[0] in {"-Qi", "-Si"}
    ] == [("-Qi", 64), ("-Si", 64), ("-Qi", 1), ("-Si", 1)]
    assert result == (
        1,
        b"",
        b"error: unable to read repository package metadata: fixture/pkg-064\n",
    )
    assert saved.read_bytes() == b"# original\n"
    assert saved.stat().st_mode & 0o777 == 0o640
    assert list(consumer.glob("saved selection.*")) == []


@pytest.mark.parametrize("strict", ["false", "true"])
def test_checker_python_parity(consumer, strict):
    checker_fixture(consumer)
    options = {"usage_strict": strict, "GITHUB_TOKEN": "token-secret"}
    expected, old_calls = run("check-installed", consumer, **options)
    actual, new_calls = run(
        "check-installed",
        consumer,
        script=ROOT / ".mise/tasks/check-installed",
        **options,
    )
    assert actual == expected == (int(strict == "true"), REPORT, b"")
    assert {tool for tool, _, _ in new_calls} == {"pacman", "timeout", "nvchecker"}

    def normalize(calls):
        return [
            (
                tool,
                [
                    "config.toml"
                    if i and args[i - 1] == "-c"
                    else Path(arg).name
                    if arg.endswith(".toml")
                    else arg
                    for i, arg in enumerate(args)
                ],
                cwd,
            )
            for tool, args, cwd in calls
            if tool not in ("jq", "vercmp")
        ]

    assert normalize(new_calls) == normalize(old_calls)
    assert not list(consumer.rglob("do-not-write"))


@pytest.mark.parametrize("interrupt", [False, True])
def test_checker_overlaps_isolated_recipes(consumer, monkeypatch, interrupt):
    names = tuple(f"pkg-{i}" for i in range(7))
    (consumer / "installed").write_text("".join(f"{name} 1-1\n" for name in names))
    paths = []
    for i, name in enumerate(names):
        log = [
            event("shared", "2")
        ]  # Deliberate collisions across independent recipes.
        if i == 1:
            log = []  # No result must not accidentally use another recipe's version.
        elif i == 2:
            log = ["rate limit reached"]
        elif i == 3:
            log = ['{"level":"error","event":"upstream rejected token-secret"}']
        config = '[__config__]\nnewver = "do-not-write"\n'
        if i == 5:
            config += "max_concurrency = 1\n"  # Keep custom global settings serial.
        config += f'[shared]\nsource = "manual"\nmanual = "{name}"\n'
        paths.append(
            recipe(
                consumer,
                name,
                "shared",
                (name,),
                log,
                status=3 if i in (2, 3) else 0,
                config=config,
            )
        )
    temp = consumer / "temps"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setenv("GITHUB_TOKEN", "token-secret")
    monkeypatch.setenv("usage_strict", "true")
    monkeypatch.setenv("SYNC_UPSTREAM", "1")
    if interrupt:
        monkeypatch.setenv("REAL_TIMEOUT", "1")
        monkeypatch.setenv("FORK_UPSTREAM", "1")

    def running(pid):
        stat = Path(f"/proc/{pid}/stat")
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False

    def until(condition):
        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.01)

    def ready(path):
        return (path / "ready").is_file() and (path / "ready").stat().st_size > 0

    def pids(path):
        return tuple(map(int, (path / "ready").read_text().split()))

    with subprocess.Popen(
        command(ROOT / ".mise/tasks/check-installed"),
        cwd=consumer,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            until(lambda: all(map(ready, paths[:2])))
            assert not any(map(ready, paths[2:]))
            if interrupt:
                proc.send_signal(signal.SIGTERM)
                assert proc.communicate(timeout=5) == (b"", b"")
                assert proc.returncode == 143
                assert not any(map(ready, paths[2:]))
                until(
                    lambda: (
                        not any(
                            running(pid) for path in paths[:2] for pid in pids(path)
                        )
                    )
                )
            else:
                for path in paths[1:5]:
                    until(lambda path=path: ready(path))
                    (path / "release").touch()
                    until(lambda path=path: not running(pids(path)[0]))
                assert not any(map(ready, paths[5:]))
                (paths[0] / "release").touch()
                until(lambda: ready(paths[5]))
                assert not ready(paths[6])
                (paths[5] / "release").touch()
                until(lambda: ready(paths[6]))
                (paths[6] / "release").touch()
                stdout, stderr = proc.communicate(timeout=5)
                assert proc.returncode == 1 and stderr == b""
                assert stdout == (
                    b"Checked 7 installed local package(s).\n\n"
                    b"Outdated (4):\n  pkg-0: 1-1 -> 2\n  pkg-4: 1-1 -> 2\n  pkg-5: 1-1 -> 2\n  pkg-6: 1-1 -> 2\n"
                    b"\nCurrent: 0\n\nWarnings (3):\n"
                    b"  pkg-1: no unambiguous upstream version returned\n"
                    b"  pkg-2: GitHub rate limit reached; set GITHUB_TOKEN in .env or retry later\n"
                    b"  pkg-3: upstream rejected [REDACTED]\n"
                )
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

    assert not list(temp.iterdir())
    assert not list(consumer.rglob("do-not-write"))
    assert all("newver" in (path / ".nvchecker.toml").read_text() for path in paths)


def test_checker_empty_and_unreadable_source(consumer, monkeypatch):
    (consumer / "installed").write_text("")
    candidate = ROOT / ".mise/tasks/check-installed"
    expected, old_calls = run("check-installed", consumer, usage_strict="true")
    actual, new_calls = run(
        "check-installed", consumer, script=candidate, usage_strict="true"
    )
    assert (
        actual
        == expected
        == (0, b"Checked 0 installed local package(s).\n\nCurrent: 0\n", b"")
    )
    assert new_calls == old_calls
    monkeypatch.setenv("PACKAGES_DIR", str(consumer / "missing"))
    expected, old_calls = run("check-installed", consumer)
    actual, new_calls = run("check-installed", consumer, script=candidate)
    assert actual == expected
    assert actual[0] == 1
    assert not new_calls and not old_calls


@pytest.mark.parametrize(
    ("sig", "group"),
    [
        (sig, group)
        for sig in (signal.SIGINT, signal.SIGTERM)
        for group in (False, True)
    ],
)
def test_checker_signal_and_tty_parity(consumer, monkeypatch, sig, group):
    (consumer / "installed").write_text("demo 1-1\n")
    recipe(consumer, "demo", "base", ("demo",), [event("demo", "1")])
    temp = consumer / "temps"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setenv("BLOCK_UPSTREAM", "1")
    output = []
    for script in (
        ORACLE / ".mise/tasks/check-installed",
        ROOT / ".mise/tasks/check-installed",
    ):
        (consumer / "ready").unlink(missing_ok=True)
        (consumer / "release").unlink(missing_ok=True)
        master, slave = pty.openpty()
        with subprocess.Popen(
            command(script),
            cwd=consumer,
            stdout=subprocess.PIPE,
            stderr=slave,
            start_new_session=True,
        ) as proc:
            os.close(slave)
            try:
                deadline = time.monotonic() + 5
                while not (consumer / "ready").exists():
                    assert proc.poll() is None and time.monotonic() < deadline
                    time.sleep(0.02)
                if group:
                    os.killpg(proc.pid, sig)
                else:
                    proc.send_signal(sig)
                (consumer / "release").touch()
                stdout, _ = proc.communicate(timeout=5)
                terminal = os.read(master, 8192)
                output.append((proc.returncode, stdout, terminal))
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                os.close(master)
        assert not list(temp.iterdir())
    assert output[0] == output[1]
    assert output[0] == (128 + sig, b"", "\r\x1b[2KChecking demo…\r\x1b[2K".encode())


def test_checker_real_timeout_escalation(consumer, monkeypatch):
    roots = [consumer, consumer / "other"]
    roots[1].mkdir()
    (roots[1] / "recipes").mkdir()
    for root in roots:
        (root / "installed").write_text("demo 1-1\n")
        recipe(root, "demo", "base", ("demo",), [event("demo", "1")])
    monkeypatch.setenv("REAL_TIMEOUT", "1")
    monkeypatch.setenv("BLOCK_UPSTREAM", "1")
    start = time.monotonic()
    procs = [
        subprocess.Popen(
            command(script),
            cwd=root,
            start_new_session=True,
            env={
                **os.environ,
                "FIXTURE": str(root),
                "PACKAGES_DIR": str(root / "recipes"),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for script, root in zip(
            (
                ORACLE / ".mise/tasks/check-installed",
                ROOT / ".mise/tasks/check-installed",
            ),
            roots,
            strict=True,
        )
    ]
    results = []
    try:
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=42)
            results.append((proc.returncode, stdout, stderr))
    finally:
        for proc in procs:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
    assert 30 < time.monotonic() - start < 44
    assert all((root / "ready").exists() for root in roots)
    expected = (
        0,
        (
            b"Checked 1 installed local package(s).\n\nCurrent: 0\n\n"
            b"Warnings (1):\n  demo: upstream timed out after 30s\n"
        ),
    )
    assert results[0][:2] == results[1][:2] == expected
    # The report already describes the timeout; no simulated shell diagnostic.
    assert b"Killed" in results[0][2]
    assert results[1][2] == b""


@pytest.fixture
def native_selection(consumer, monkeypatch):
    root = consumer / "host"
    dbpath = root / "db with space"
    local = dbpath / "local"
    local.mkdir(parents=True)
    (local / "ALPM_DB_VERSION").write_text("9\n")
    sync = dbpath / "sync"
    sync.mkdir()
    include = root / "repos.conf"
    include.write_text(
        "[earlier]\nServer = file:///unused\n[fixture]\nServer = file:///unused\n"
    )
    config = root / "pacman.conf"
    config.write_text(
        f"[options]\nRootDir = {root}\nDBPath = {dbpath}\nSigLevel = Never\nInclude = {include}\n"
    )
    monkeypatch.setenv("FIXTURE_PACMAN_CONF", str(config))
    for name in ("pacman", "pacman-conf"):
        wrapper = consumer / "bin" / name
        wrapper.unlink()
        wrapper.write_text(
            f'#!/usr/bin/env bash\nexec /usr/bin/{name} --config "$FIXTURE_PACMAN_CONF" "$@"\n'
        )
        wrapper.chmod(0o700)
    recipe(consumer, "demo", "demo", ("demo",))
    local_descriptor(dbpath, "other", "2-1")
    return config, dbpath


def sync_fixture(dbpath, name, packager):
    data = b"%NAME%\ndemo\n\n%VERSION%\n9-1\n\n"
    if packager is not None:
        data += f"%PACKAGER%\n{packager}\n\n".encode()
    with tarfile.open(dbpath / "sync" / f"{name}.db", "w:gz") as archive:
        entry = tarfile.TarInfo("demo-9-1/desc")
        entry.size = len(data)
        archive.addfile(entry, io.BytesIO(data))


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "empty",
        "unreadable",
        "nonregular",
        "wrong-version",
        "missing-name",
        "duplicate",
        "truncated",
        "no-packager",
        "empty-packager",
        "unknown-field",
    ],
)
def test_native_descriptor_failure_preserves_selection(
    consumer, native_selection, damage
):
    config, dbpath = native_selection
    descriptor = local_descriptor(dbpath, "demo", "1-1")
    text = descriptor.read_text()
    sync_fixture(dbpath, "earlier", "Other Repository")
    sync_fixture(dbpath, "fixture", None if damage == "missing" else "Fixture Packager")
    match damage:
        case "missing":
            descriptor.unlink()
        case "empty":
            descriptor.write_bytes(b"")
        case "unreadable":
            assert os.geteuid() != 0, "validate permissions without root"
            descriptor.chmod(0)
        case "nonregular":
            descriptor.unlink()
            descriptor.mkdir()
        case "wrong-version":
            descriptor.write_text(text.replace("1-1", "0-1"))
        case "missing-name":
            descriptor.write_text(text.removeprefix("%NAME%\ndemo\n\n"))
        case "duplicate":
            descriptor.write_text(text + "%PACKAGER%\nFixture Packager\n\n")
        case "truncated":
            descriptor.write_text(text + "%ARCH%\n")
        case "no-packager":
            descriptor.write_text(text.split("%PACKAGER%")[0])
        case "empty-packager":
            descriptor.write_text(text.replace("Fixture Packager", ""))
        case "unknown-field":
            descriptor.write_text(text + "%BOGUS%\ninvalid\n\n")

    saved = consumer / "saved selection"
    saved.write_bytes(b"# prior\n")
    saved.chmod(0o640)
    if damage in {"missing", "missing-name", "truncated"}:
        # The old task fell through even with a clean-looking native result.
        old, _ = run("pkg/select-installed", consumer, usage_dry_run="true")
        assert old == (0, b"demo\n", b"")

        # The qualified binding cannot distinguish these facts from readable
        # or complete input without a separate descriptor check.
        conf = ["/usr/bin/pacman-conf", "--config", config]
        root, native_dbpath = (
            subprocess.check_output([*conf, setting], text=True).strip()
            for setting in ("RootDir", "DBPath")
        )
        handle = pyalpm.Handle(root, native_dbpath)
        installed = handle.get_localdb().get_pkg("demo")
        sync = handle.register_syncdb("fixture", 0).get_pkg("demo")
        assert installed is not None and sync is not None
        assert (installed.name, installed.version) == ("demo", "1-1")
        assert (
            installed.packager
            == sync.packager
            == (None if damage == "missing" else "Fixture Packager")
        )

    for preview in ("false", "true"):
        corrected, _ = run(
            "pkg/select-installed", consumer, ROOT, usage_dry_run=preview
        )
        assert corrected[0] == 1 and corrected[1] == b""
        assert b"installed package" in corrected[2] and b"demo" in corrected[2]
        assert saved.read_bytes() == b"# prior\n"
        assert saved.stat().st_mode & 0o777 == 0o640
    assert list(consumer.glob("saved selection.*")) == []


def test_native_empty_optional_url_is_selectable(consumer, native_selection):
    _, dbpath = native_selection
    descriptor = local_descriptor(dbpath, "demo", "1-1")
    descriptor.write_bytes(descriptor.read_bytes() + b"%ARCH%\nany\n\n%URL%\n\n")
    sync_fixture(dbpath, "earlier", "Other Repository")
    sync_fixture(dbpath, "fixture", "Fixture Packager")
    saved = consumer / "saved selection"
    saved.write_bytes(b"# prior\n")
    saved.chmod(0o640)

    preview, _ = run("pkg/select-installed", consumer, ROOT, usage_dry_run="true")
    assert preview == (0, b"demo\n", b"")
    assert saved.read_bytes() == b"# prior\n" and saved.stat().st_mode & 0o777 == 0o640

    applied, _ = run("pkg/select-installed", consumer, ROOT, usage_dry_run="false")
    assert applied == (0, f"Wrote 1 package(s) to {saved}\n".encode(), b"")
    assert saved.read_bytes() == b"demo\n" and saved.stat().st_mode & 0o777 == 0o600
    assert list(consumer.glob("saved selection.*")) == []


@pytest.mark.parametrize(
    ("present", "packager", "expected"),
    [
        (False, "Fixture Packager", b"\n"),
        (True, "Fixture Packager", b"demo\n"),
        (True, "Other Repository", b"\n"),
    ],
)
def test_native_clean_selection_uses_only_named_sync_repo(
    consumer,
    native_selection,
    present,
    packager,
    expected,
):
    _, dbpath = native_selection
    if present:
        local_descriptor(dbpath, "demo", "2:1-1")
    sync_fixture(dbpath, "earlier", "Other Repository")
    sync_fixture(dbpath, "fixture", packager)
    old, _ = run("pkg/select-installed", consumer, usage_dry_run="true")
    corrected, _ = run("pkg/select-installed", consumer, ROOT, usage_dry_run="true")
    assert corrected == old == (0, expected, b"")


@pytest.mark.parametrize("codepoint", [0xD800, 0xDC00])
def test_checker_rejects_malformed_unicode(consumer, codepoint):
    surrogate = chr(codepoint)
    (consumer / "installed").write_text("demo 1-1\n")
    recipe(
        consumer,
        "demo",
        "base",
        ("demo",),
        [event("demo", surrogate), event("demo", "2")],
    )
    result, _ = run("check-installed", consumer, ROOT)
    assert result[0] == 0 and result[2] == b""
    assert b"demo: 1-1 -> 2\n" in result[1]


@pytest.mark.parametrize("stale", [False, True])
def test_checker_ignores_consumer_python_and_will_not_provision(
    consumer, monkeypatch, stale
):
    toolkit = consumer / "toolkit"
    script = toolkit / ".mise/tasks/check-installed"
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".mise/tasks/check-installed", script)
    (toolkit / ".mise/lib").mkdir()
    shutil.copyfile(
        ROOT / ".mise/lib/packaging_env.py", toolkit / ".mise/lib/packaging_env.py"
    )
    active = consumer / "active"
    active.mkdir()
    monkeypatch.setenv("VIRTUAL_ENV", str(active))
    monkeypatch.setenv("PYTHONPATH", str(active))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(active))
    for tool in ("python", "uv"):
        target = consumer / "bin" / tool
        target.write_text('#!/bin/sh\ntouch "$FIXTURE/unexpected"\nexit 99\n')
        target.chmod(0o700)
    if stale:
        (toolkit / ".venv/bin").mkdir(parents=True)
        (toolkit / ".venv/bin/python").symlink_to(consumer / "bin/python")
        (toolkit / ".venv/.toolkit-ready").write_text('{"project_sha256": "stale"}\n')
        # The fingerprint decodes a project without using the project's Python.
        (toolkit / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
        (toolkit / "uv.lock").write_bytes((ROOT / "uv.lock").read_bytes())
    result, trace = run("check-installed", consumer, script=script)
    assert result[0] == 1 and not result[1] and not trace
    assert b"Python environment not ready" in result[2]
    assert (b"dependency configuration changed" in result[2]) == stale
    assert not (consumer / "unexpected").exists()
    assert (toolkit / ".venv").exists() == stale


def test_checker_rejects_null_bytes_in_upstream_version(consumer):
    (consumer / "installed").write_text("demo 1-1\n")
    recipe(consumer, "demo", "base", ("demo",), [event("demo", "2\0.0\n")])
    result, _ = run("check-installed", consumer, ROOT, usage_strict="true")
    assert result[0] == 1 and result[2] == b""
    assert b"demo: no unambiguous upstream version returned" in result[1]
    assert b"Outdated" not in result[1]


@pytest.mark.parametrize("error", ["rename", "term"])
def test_retained_selection_replacement_failure(consumer, error):
    recipe(consumer, "demo", "demo", ("demo",))
    local_descriptor(consumer / "fixture db", "demo", "1-1")
    (consumer / "installed").write_text("demo 1-1\n")
    (consumer / "sync").write_text("fixture demo 1-1\n")
    saved = consumer / "saved selection"
    saved.write_bytes(b"# prior\n")
    saved.chmod(0o640)
    rename = consumer / "bin/mv"
    rename.write_text(
        "#!/bin/sh\n"
        + (
            'kill -TERM "$PPID"\n'
            if error == "term"
            else "echo fixture-rename-error >&2\n"
        )
        + "exit 47\n"
    )
    rename.chmod(0o700)
    old, _ = run("pkg/select-installed", consumer)
    new, _ = run(
        "pkg/select-installed", consumer, ROOT / "tests/fixtures/phase5a-installed"
    )
    assert old == new and old[0] != 0 and not old[1]
    assert saved.read_bytes() == b"# prior\n"
    assert saved.stat().st_mode & 0o777 == 0o640


def test_checker_shared_mise_task_uses_its_toolkit(consumer, monkeypatch):
    invocation = recipe(consumer, "demo", "base", ("demo",))
    (consumer / "installed").write_text("demo 1-1\n")
    fake_python = consumer / "bin/python"
    fake_python.write_text('#!/bin/sh\ntouch "$FIXTURE/unexpected"\nexit 99\n')
    fake_python.chmod(0o700)
    (consumer / "installed_check.py").write_text(
        'raise RuntimeError("wrong consumer module")\n'
    )
    monkeypatch.setenv("VIRTUAL_ENV", str(consumer / "foreign active env"))
    monkeypatch.setenv("PYTHONPATH", str(consumer))
    for scope in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"MISE_{scope}_DIR", str(consumer / f"mise-{scope.lower()}"))
    config = consumer / "mise.toml"
    config.write_text(
        "[settings.task]\nrun_auto_install = false\n"
        f'[task_config]\nincludes = ["{ROOT}/.mise/tasks"]\n'
        '[vars]\npackaging_state_lock = "installed-contract-consumer"\n'
    )
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(consumer))
    proc = subprocess.run(
        ["mise", "run", "--skip-tools", "check-installed", "--strict"],
        cwd=invocation,
        check=False,
        capture_output=True,
        timeout=15,
    )
    assert (proc.returncode, proc.stdout) == (
        1,
        b"Checked 1 installed local package(s).\n\nCurrent: 0\n\nSkipped (1):\n  demo: no nvchecker config\n",
    ), proc.stderr
    assert not (consumer / "unexpected").exists()
    assert not (consumer / "saved selection").exists()


def test_phase5b_byte_order_replaces_associative_iteration(consumer):
    names = ("affine", "affine-git")
    for name in names:
        recipe(consumer, name, name, (*names, name))
        local_descriptor(consumer / "fixture db", name, "1-1")
    (consumer / "installed").write_text("affine-git 1-1\naffine 1-1\n")
    (consumer / "sync").write_text("fixture affine-git 1-1\nfixture affine 1-1\n")
    for checkout, ordered in (
        (ROOT / "tests/fixtures/phase5a-installed", names[::-1]),
        (ROOT, names),
    ):
        result, calls = run(
            "pkg/select-installed", consumer, checkout, usage_dry_run="true"
        )
        assert result == (0, os.fsencode(ordered[0]) + b"\n", b"")
        info = [
            args
            for cmd, args, _ in calls
            if cmd == "pacman" and args[0] in ("-Qi", "-Si")
        ]
        if checkout == ROOT:
            assert info == [
                ["-Qi", "--", *ordered],
                ["-Si", "--", *(f"fixture/{name}" for name in ordered)],
            ]
        else:
            assert [args[-1] for args in info if args[0] == "-Qi"] == list(ordered)


def test_consumer_lock_serializes_both_installed_mutations(consumer, monkeypatch):
    directory = recipe(consumer, "demo", "demo", ("demo",))
    logs = directory / "logs"
    logs.mkdir()
    saved = consumer / "saved selection"
    saved.write_bytes(b"old\n")
    local_descriptor(consumer / "fixture db", "demo", "1-1")
    (consumer / "installed").write_text("demo 1-1\n")
    (consumer / "sync").write_text("fixture demo 1-1\n")
    monkeypatch.setenv("MISE_OFFLINE", "true")
    monkeypatch.setenv("PYTHONPATH", str(consumer))
    monkeypatch.setenv("VIRTUAL_ENV", str(consumer / "foreign"))
    for module in ("installed_selection", "clean"):
        (consumer / f"{module}.py").write_text("raise RuntimeError('consumer module')")
    for scope in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"MISE_{scope}_DIR", str(consumer / scope))
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(consumer))
    (consumer / "mise.toml").write_text(
        f'[task_config]\nincludes = ["{ROOT}/.mise/tasks"]\n'
        '[vars]\npackaging_state_lock = "consumer-resources"\n'
        '[tasks.hold]\nlock = "{{ vars.packaging_state_lock }}"\n'
        'run = "touch ready && while [ ! -f release ]; do sleep 0.05; done"\n'
    )
    cli = ["mise", "run", "--skip-tools"]
    jobs = []
    try:
        holder = subprocess.Popen([*cli, "hold"], cwd=consumer)
        jobs.append(holder)
        deadline = time.monotonic() + 10
        while not (consumer / "ready").exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        for args in (["pkg:select-installed"], ["clean", "--force"]):
            jobs.append(subprocess.Popen([*cli, *args], cwd=directory))
        time.sleep(0.3)
        assert all(job.poll() is None for job in jobs)
        assert not (consumer / "trace").exists()
        assert logs.is_dir() and saved.read_bytes() == b"old\n"
    finally:
        (consumer / "release").touch()
        for job in jobs:
            try:
                job.wait(timeout=15)
            except subprocess.TimeoutExpired:
                job.kill()
                job.wait()
    assert all(job.returncode == 0 for job in jobs)
    assert saved.read_bytes() == b"demo\n" and not logs.exists()


def test_checker_empty_output_name_diagnostic(consumer):
    (consumer / "installed").write_text("")
    metadata = recipe(consumer, "demo", "base", ("",)) / ".SRCINFO"
    result, _ = run("check-installed", consumer, ROOT)
    assert result == (
        0,
        b"Checked 0 installed local package(s).\n\nCurrent: 0\n",
        os.fsencode(f"warning: empty pkgname in {metadata}\n"),
    )


@pytest.mark.parametrize("kind", ["directory", "dangling", "unreadable"])
def test_checker_srcinfo_read_diagnostics(consumer, kind):
    (consumer / "installed").write_text("demo 1-1\n")
    metadata = recipe(consumer, "a", "base", ("demo",)) / ".SRCINFO"
    recipe(consumer, "b", "base", ("demo",))
    if kind == "directory":
        metadata.unlink()
        metadata.mkdir()
        detail = "Is a directory"
    elif kind == "dangling":
        metadata.unlink()
        metadata.symlink_to(consumer / "absent")
        detail = "No such file or directory"
    else:
        metadata.chmod(0)
        detail = "Permission denied"
    result, _ = run("check-installed", consumer, ROOT)
    assert result[2] == os.fsencode(f"error: unable to read {metadata}: {detail}\n")
    if kind == "directory":
        assert result[:2] == (
            0,
            b"Checked 1 installed local package(s).\n\nCurrent: 0\n\nSkipped (1):\n  demo: no nvchecker config\n",
        )
    else:
        assert result[:2] == (1, b"")


def test_checker_reads_unterminated_srcinfo_line(consumer):
    (consumer / "installed").write_text("demo 1-1\n")
    metadata = recipe(consumer, "demo", "base", ("demo",)) / ".SRCINFO"
    metadata.write_bytes(metadata.read_bytes().rstrip(b"\n"))
    result, _ = run("check-installed", consumer, ROOT, usage_strict="true")
    assert result[0] == 1 and result[2] == b""
    assert b"demo: no nvchecker config\n" in result[1]


@pytest.mark.parametrize("listing", ["demo\n", "demo 1-1 extra\n", "demo 1\0-1\n"])
def test_checker_rejects_invalid_installed_listing(consumer, listing):
    (consumer / "installed").write_text(listing)
    result, calls = run("check-installed", consumer, ROOT)
    assert result == (1, b"", b"error: invalid installed package listing\n")
    assert [tool for tool, _, _ in calls] == ["pacman"]
