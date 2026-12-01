# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent Bash behavior and candidate replay on isolated consumer inputs."""

import io
import json
import os
import pty
import re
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
    for tool in ("pacman", "nvchecker", "timeout", "vercmp", "jq"):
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


def event(name, version):
    return json.dumps({"event": "updated", "name": name, "version": version})


def run(task, root, checkout=ORACLE, *, script=None, **env):
    (root / "trace").unlink(missing_ok=True)
    proc = subprocess.run(
        ["bash", script or checkout / ".mise/tasks" / task],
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
                [Path(arg).name if arg.endswith(".toml") else arg for arg in args],
                cwd,
            )
            for tool, args, cwd in calls
            if tool not in ("jq", "vercmp")
        ]

    assert normalize(new_calls) == normalize(old_calls)
    assert not list(consumer.rglob("do-not-write"))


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
            ["bash", script],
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
            ["bash", script],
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
    # Bash includes the script path, line number and killed PID in this
    # job diagnostic. Both shells must emit it, not leak the fixture log.
    normalized = [
        re.sub(rb"^.*?: line [0-9]+: +[0-9]+ ", b"", result[2], flags=re.MULTILINE)
        for result in results
    ]
    assert normalized[0] == normalized[1]
    assert b"Killed" in normalized[0]


def test_native_lost_descriptor_is_not_a_selection_miss(consumer, monkeypatch):
    root = consumer / "host"
    dbpath = root / "db"
    local = dbpath / "local"
    (local / "demo-1-1").mkdir(parents=True)
    (local / "ALPM_DB_VERSION").write_text("9\n")
    # The directory exists but the local descriptor does not. Sync has an
    # otherwise readable record without Packager, also printed as "None".
    sync = dbpath / "sync"
    sync.mkdir()
    data = b"%NAME%\ndemo\n\n%VERSION%\n1-1\n\n"
    with tarfile.open(sync / "fixture.db", "w:gz") as archive:
        entry = tarfile.TarInfo("demo-1-1/desc")
        entry.size = len(data)
        archive.addfile(entry, io.BytesIO(data))
    include = root / "repos.conf"
    include.write_text("[fixture]\nServer = file:///unused\n")
    config = root / "pacman.conf"
    config.write_text(
        f"[options]\nRootDir = {root}\nDBPath = {dbpath}\nSigLevel = Never\nInclude = {include}\n"
    )
    monkeypatch.setenv("FIXTURE_PACMAN_CONF", str(config))
    wrapper = consumer / "bin/pacman"
    wrapper.unlink()
    wrapper.write_text(
        '#!/usr/bin/env bash\nexec /usr/bin/pacman --config "$FIXTURE_PACMAN_CONF" "$@"\n'
    )
    wrapper.chmod(0o700)

    conf = ["/usr/bin/pacman-conf", "--config", config]
    effective_root, effective_db = (
        subprocess.check_output([*conf, setting], text=True).strip()
        for setting in ("RootDir", "DBPath")
    )
    handle = pyalpm.Handle(effective_root, effective_db)
    installed = handle.get_localdb().get_pkg("demo")
    published = handle.register_syncdb("fixture", 0).get_pkg("demo")
    assert installed is not None and published is not None
    assert installed.version == published.version == "1-1"
    assert installed.packager is None and published.packager is None

    # Capture baseline behavior without applying this selection in production.
    recipe(consumer, "demo", "demo", ("demo",))
    saved = consumer / "saved selection"
    saved.write_bytes(b"prior\n")
    result, _ = run("pkg/select-installed", consumer, usage_dry_run="false")
    assert result == (0, f"Wrote 1 package(s) to {saved}\n".encode(), b"")
    assert saved.read_bytes() == b"demo\n"
    assert not (local / "demo-1-1/desc").exists()


def test_checker_malformed_unicode_parity(consumer):
    (consumer / "installed").write_text("demo 1-1\n")
    recipe(
        consumer,
        "demo",
        "base",
        ("demo",),
        [r'{"event":"updated","name":"demo","version":"\ud800"}', event("demo", "2")],
    )
    old, _ = run("check-installed", consumer)
    new, _ = run(
        "check-installed", consumer, script=ROOT / ".mise/tasks/check-installed"
    )
    assert old == new
    assert b"demo: 1-1 -> 2" in old[1]


@pytest.mark.parametrize("stale", [False, True])
def test_checker_ignores_consumer_python_and_will_not_provision(
    consumer, monkeypatch, stale
):
    toolkit = consumer / "toolkit"
    script = toolkit / ".mise/tasks/check-installed"
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / ".mise/tasks/check-installed", script)
    (toolkit / ".mise/lib").mkdir()
    shutil.copyfile(
        ROOT / ".mise/lib/python-env.sh", toolkit / ".mise/lib/python-env.sh"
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
        (toolkit / ".venv/.toolkit-ready").write_text("stale\n")
        # The fingerprint decodes a project without using the project's Python.
        (toolkit / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
        (toolkit / "uv.lock").write_bytes((ROOT / "uv.lock").read_bytes())
        target = toolkit / ".mise/scripts"
        target.mkdir()
        shutil.copyfile(
            ROOT / ".mise/scripts/python-ready.py", target / "python-ready.py"
        )
    result, trace = run("check-installed", consumer, script=script)
    assert result[0] == 1 and not result[1] and not trace
    assert b"Python environment not ready" in result[2]
    assert (b"dependency configuration changed" in result[2]) == stale
    assert not (consumer / "unexpected").exists()
    assert (toolkit / ".venv").exists() == stale


def test_checker_raw_event_text_parity(consumer):
    (consumer / "installed").write_text("demo 1-1\n")
    recipe(consumer, "demo", "base", ("demo",), [event("demo", "2\0.0\n")])
    old, _ = run("check-installed", consumer)
    new, _ = run(
        "check-installed", consumer, script=ROOT / ".mise/tasks/check-installed"
    )
    assert old[:2] == new[:2] and b"demo: 1-1 -> 2.0" in old[1]
    assert old[2].split(b": ", 2)[2] == new[2].split(b": ", 2)[2]
    assert b"ignored null byte in input" in new[2]


@pytest.mark.parametrize("error", ["rename", "term"])
def test_retained_selection_replacement_failure(consumer, error):
    recipe(consumer, "demo", "demo", ("demo",))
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
    new, _ = run("pkg/select-installed", consumer, ROOT)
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
