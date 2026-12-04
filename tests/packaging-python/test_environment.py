# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5A contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import time

import pytest
from test_entrypoints import REFERENCE, ROOT, invoke

UV_FIXTURE = """#!/usr/bin/python3 -IB
import os
import shutil
import sys
import time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("uv fixture")
    raise SystemExit(0)
assert sys.argv[1:8] == [
    "sync", "--locked", "--no-cache", "--python", "/usr/bin/python",
    "--no-managed-python", "--no-python-downloads",
]
group = sys.argv[8:]
assert group in ([], ["--group", "dev"])
root = Path.cwd()
venv = root / ".venv"
assert os.environ["UV_PROJECT_ENVIRONMENT"] == str(venv)
assert os.environ["PATH"] == "/usr/bin:/bin"
assert not ({"PYTHONPATH", "VIRTUAL_ENV", "LD_LIBRARY_PATH", "UV_CACHE_DIR"} & os.environ.keys())
assert not venv.exists()
(root / "uv-called").write_text(str(venv))
if (root / "stall").exists():
    for i in range(100):
        if (root / "release").exists():
            break
        time.sleep(0.05)
    else:
        raise SystemExit(95)
if (root / "fail").exists():
    venv.mkdir()
    (venv / "partial").touch()
    raise SystemExit(47)
shutil.copytree(SOURCE, venv, symlinks=True, ignore=shutil.ignore_patterns(".toolkit-ready"))
if not group:
    site = next((venv / "lib").glob("python*/site-packages"))
    for name in ("pytest", "ruff", "hypothesis"):
        for info in site.glob(f"{name}-*.dist-info"):
            shutil.rmtree(info)
        (venv / "bin" / name).unlink(missing_ok=True)
"""


@pytest.fixture
def toolkit(tmp_path):
    root = tmp_path / "toolkit checkout"
    root.mkdir()
    for name in (".mise/tasks", ".mise/lib", "pyproject.toml", "uv.lock"):
        source = ROOT / name
        target = root / name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    bin_dir = root / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(UV_FIXTURE.replace("SOURCE", repr(str(ROOT / ".venv"))))
    uv.chmod(0o700)
    mise = bin_dir / "mise"
    mise.write_text(
        '#!/bin/sh\n[ "$1" = -C ] && [ "$2" = "${0%/bin/mise}" ] && '
        '[ "$*" = "-C $2 which uv --tool aqua:astral-sh/uv" ] || exit 93\n'
        'printf "%s\\n" "${0%/mise}/uv"\n'
    )
    mise.chmod(0o700)
    return root


def task_env(root, **extra):
    return {
        **os.environ,
        "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
        "VIRTUAL_ENV": str(root.parent / "consumer-venv"),
        "PYTHONPATH": str(root.parent / "consumer-modules"),
        "UV_PROJECT_ENVIRONMENT": str(root.parent / "consumer-venv"),
        "UV_CACHE_DIR": str(root.parent / "consumer-cache"),
        **extra,
    }


def task(root, name, **extra):
    return invoke(
        root / ".mise/tasks" / name, env=task_env(root, **extra), cwd=root.parent
    )


def setup_process(root, **extra):
    return subprocess.Popen(
        [root / ".mise/tasks/py/sync"],
        env=task_env(root, **extra),
        cwd=root.parent,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_direct_doctor_matches_frozen_contract(tmp_path):
    names = [
        "arch-nspawn",
        "bash",
        "bsdtar",
        "curl",
        "dirname",
        "findmnt",
        "git",
        "gpg",
        "makechrootpkg",
        "makepkg",
        "mkarchroot",
        "nvchecker",
        "paccache",
        "pacman",
        "pacman-conf",
        "pkgctl",
        "python3",
        "repo-add",
        "repo-remove",
        "sudo",
        "updpkgsums",
        "vercmp",
    ]
    for name in names:
        (tmp_path / name).symlink_to(
            "/bin/true" if name != "dirname" else "/usr/bin/dirname"
        )

    for expected in (1, 0):
        env = {"PATH": str(tmp_path)}
        old = invoke("/bin/bash", REFERENCE / ".mise/tasks/doctor", env=env)
        new = invoke(ROOT / ".mise/tasks/doctor", env=env)
        assert (new.returncode, new.stdout, new.stderr) == (
            old.returncode,
            old.stdout,
            old.stderr,
        )
        assert new.returncode == expected
        if expected:
            for name in ("jq", "timeout"):
                (tmp_path / name).symlink_to("/bin/true")


def test_missing_doctor_does_not_use_consumer_python(toolkit):
    foreign = toolkit.parent / "consumer-venv/bin"
    foreign.mkdir(parents=True)
    for name in ("uv", "python", "python3"):
        executable = foreign / name
        executable.write_text("#!/bin/sh\nexit 95\n")
        executable.chmod(0o700)
    modules = toolkit.parent / "consumer-modules"
    modules.mkdir()
    (modules / "packaging_env.py").write_text('raise RuntimeError("wrong module")\n')
    result = task(toolkit, "doctor", usage_python="true", PATH=f"{foreign}:/usr/bin")
    assert result.returncode == 1
    assert b"missing .venv" in result.stderr
    assert not (toolkit / ".venv").exists()


@pytest.mark.parametrize("dev", [False, True])
def test_setup_final_path_and_idempotence(toolkit, dev):
    assert not (toolkit / ".venv").exists()
    before = (toolkit / "uv.lock").read_bytes()
    options = {"usage_dev": "true"} if dev else {}
    result = task(toolkit, "py/sync", **options)
    assert result.returncode == 0, result.stderr
    assert (toolkit / "uv-called").read_text() == str(toolkit / ".venv")
    ready = toolkit / ".venv/.toolkit-ready"
    profile = "dev" if dev else "runtime"
    assert json.loads(ready.read_text())["profile"] == profile
    assert ready.stat().st_mode & 0o777 == 0o600
    old_stat = ready.stat()
    (toolkit / "uv-called").unlink()
    (toolkit / "bin/mise").unlink()
    for flags in ({}, options):
        again = task(toolkit, "py/sync", **flags)
        assert again.returncode == 0 and not again.stderr
        assert (b"development" if dev else b"runtime") in again.stdout
    assert not (toolkit / "uv-called").exists()
    assert ready.stat().st_ino == old_stat.st_ino
    assert ready.stat().st_mtime_ns == old_stat.st_mtime_ns
    assert (toolkit / "uv.lock").read_bytes() == before
    if not dev:
        request = task(toolkit, "py/sync", usage_dev="true")
        assert request.returncode == 1
        assert b"missing requested development dependencies" in request.stderr
        assert not list(toolkit.glob(".venv-backup.*"))


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("project_sha256", b"dependency configuration changed"),
        ("lock_sha256", b"dependency configuration changed"),
        ("libalpm_sha256", b"native ABI fingerprint changed"),
        (None, b"incomplete provisioning"),
    ],
)
def test_unready_environment_is_not_modified(toolkit, key, message):
    shutil.copytree(ROOT / ".venv", toolkit / ".venv", symlinks=True)
    stamp = toolkit / ".venv/.toolkit-ready"
    if key:
        old = json.loads(stamp.read_text())
        stamp.write_text(json.dumps({**old, key: "old"}))
    else:
        stamp.unlink()
    for name, options in (
        ("py/sync", {}),
        ("doctor", {"usage_python": "true"}),
        ("py/lint", {}),
    ):
        result = task(toolkit, name, **options)
        assert result.returncode == 1 and message in result.stderr
    assert not (toolkit / "uv-called").exists()
    assert not list(toolkit.glob(".venv-backup.*"))


@pytest.mark.parametrize("fail", [False, True])
def test_explicit_rebuild_keeps_complete_backup(toolkit, fail):
    venv = toolkit / ".venv"
    shutil.copytree(ROOT / ".venv", venv, symlinks=True)
    original_stamp = venv / ".toolkit-ready"
    original_stamp.write_text(
        original_stamp.read_text().replace(
            '"libalpm_sha256": "', '"libalpm_sha256": "MISMATCH-'
        )
    )
    original_bytes = original_stamp.read_bytes()
    original_inode = venv.stat().st_ino
    if fail:
        (toolkit / "fail").touch()
    result = task(toolkit, "py/sync", usage_rebuild="true")
    [backup] = toolkit.glob(".venv-backup.*/.venv")
    assert result.returncode == (47 if fail else 0), result.stderr
    assert os.fsencode(backup) in result.stdout
    assert backup.stat().st_ino == original_inode
    assert (backup / ".toolkit-ready").read_bytes() == original_bytes
    assert (venv / "partial").exists() == fail
    assert original_stamp.exists() == (not fail)
    if fail:
        recovery = task(toolkit, "py/sync")
        assert recovery.returncode == 1
        assert b"incomplete provisioning" in recovery.stderr
    else:
        assert json.loads(original_stamp.read_text())["profile"] == "runtime"


def test_rebuild_refuses_external_directory_symlink(toolkit):
    outside = toolkit.parent / "outside"
    outside.mkdir()
    (toolkit / ".venv").symlink_to(outside, target_is_directory=True)
    result = task(toolkit, "py/sync", usage_rebuild="true")
    assert result.returncode == 1 and b"symlink" in result.stderr
    assert not list(outside.iterdir())
    assert not list(toolkit.glob(".venv-backup.*"))


def test_nonregular_readiness_stamp_is_not_read(toolkit):
    (toolkit / ".venv/bin").mkdir(parents=True)
    (toolkit / ".venv/bin/python").symlink_to("/usr/bin/python")
    os.mkfifo(toolkit / ".venv/.toolkit-ready")
    result = task(toolkit, "py/sync")
    assert result.returncode == 1 and b"incomplete provisioning" in result.stderr
    assert not (toolkit / "uv-called").exists()


@pytest.mark.parametrize("outcome", ["success", "failure", "interrupt"])
def test_build_lease_blocks_rebuild_until_worker_exits(toolkit, tmp_path, outcome):
    from test_build_chroot_contract import prepare

    env_dir = toolkit / ".venv"
    shutil.copytree(ROOT / ".venv", env_dir, symlinks=True)
    sentinel = env_dir / "untouched"
    sentinel.write_bytes(b"original")
    stamp = env_dir / ".toolkit-ready"
    original = (env_dir.stat().st_ino, stamp.read_bytes(), sentinel.stat().st_ino)
    dest = tmp_path / "consumer"
    args, env, cwd = prepare("pkg:build", "explicit", dest, toolkit)
    native = dest / "bin/makechrootpkg"
    # Stop inside the first native build, after both nested setup tasks exit.
    mock = native.with_name("native") / native.name
    mock.parent.mkdir()
    native.rename(mock)
    native.write_text("""#!/usr/bin/python3 -IB
import os, sys
from pathlib import Path
here = Path(__file__).parent
if Path.cwd().name == "library":
    (here / "ready").write_text(str(os.getppid()))
    if (here / "release").open("rb", buffering=0).read(4) == b"fail":
        sys.exit(47)
os.execv(here / "native/makechrootpkg", sys.argv)
""")
    native.chmod(0o755)
    ready = native.parent / "ready"
    gate = native.parent / "release"
    os.mkfifo(ready)
    os.mkfifo(gate)
    fd = os.open(ready, os.O_RDWR | os.O_NONBLOCK)
    # Opening both ends also bounds cleanup if the worker exits before release.
    release = os.open(gate, os.O_RDWR)
    try:
        with subprocess.Popen(
            [env["FIXTURE_MISE"], *args[1:]],
            cwd=cwd,
            env=env,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            try:
                assert select.select([fd], [], [], 30)[0], (
                    "native build failed to reach barrier"
                )
                worker = int(os.read(fd, 128))
                if outcome == "success":
                    # A second mise invocation uses the same consumer lock.
                    waiting = subprocess.run(
                        [
                            env["FIXTURE_MISE"],
                            "run",
                            "--lock-timeout",
                            "1s",
                            "pkg:plan",
                        ],
                        cwd=cwd,
                        env=env,
                        capture_output=True,
                        timeout=15,
                        check=False,
                    )
                    assert (
                        waiting.returncode != 0 and b"lock" in waiting.stderr.lower()
                    ), waiting.stderr
                busy = task(toolkit, "py/sync", usage_rebuild="true")
                assert busy.returncode == 1 and b"environment busy" in busy.stderr
                assert original == (
                    env_dir.stat().st_ino,
                    stamp.read_bytes(),
                    sentinel.stat().st_ino,
                )
                assert not (toolkit / "uv-called").exists()
                assert not list(toolkit.glob(".venv-backup.*"))
                if outcome == "interrupt":
                    os.kill(worker, signal.SIGTERM)
                else:
                    os.write(release, b"fail" if outcome == "failure" else b"go")
                _, err = process.communicate(timeout=30)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
    finally:
        os.close(fd)
        os.close(release)
    if outcome == "success":
        assert process.returncode == 0, err
        assert '"-Sy", "--noconfirm"' in (dest / "calls").read_text()
    else:
        assert process.returncode != 0
        assert "repo-add" not in (dest / "calls").read_text()
    assert not list((dest / "resource/tmp").iterdir())
    rebuilt = task(toolkit, "py/sync", usage_rebuild="true", usage_dev="true")
    assert rebuilt.returncode == 0, rebuilt.stderr
    (saved,) = toolkit.glob(".venv-backup.*/.venv/untouched")
    assert saved.read_bytes() == b"original" and not sentinel.exists()


@pytest.mark.parametrize("terminate", [False, True])
def test_provisioning_excludes_second_setup_and_runtime(toolkit, terminate):
    (toolkit / "stall").touch()
    with setup_process(toolkit) as active:
        deadline = time.monotonic() + 5
        try:
            while not (toolkit / "uv-called").exists() and time.monotonic() < deadline:
                time.sleep(0.025)
            assert (toolkit / "uv-called").exists()
            if terminate:
                active.send_signal(signal.SIGTERM)
                assert active.wait(timeout=5) == -signal.SIGTERM
            assert not (toolkit / ".venv/.toolkit-ready").exists()
            for name, options in (
                ("py/sync", {"usage_rebuild": "true"}),
                ("doctor", {"usage_python": "true"}),
            ):
                result = task(toolkit, name, **options)
                assert result.returncode == 1 and b"environment busy" in result.stderr
        finally:
            (toolkit / "release").touch()
            _, stderr = active.communicate(timeout=10)
        if not terminate:
            assert active.returncode == 0, stderr
    fd = os.open(toolkit, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    finally:
        os.close(fd)
    assert (toolkit / ".venv/.toolkit-ready").exists() == (not terminate)


def test_mise_includes_nested_tasks_and_local_override(toolkit):
    consumer = toolkit.parent / "independent consumer"
    invocation = consumer / "subdirectory"
    invocation.mkdir(parents=True)
    (consumer / "pyproject.toml").write_text("[project]\nname = 'foreign'\n")
    (consumer / ".venv").mkdir()
    mise = shutil.which("mise")
    config = consumer / "mise.toml"
    config.write_text(
        f"""
min_version = "2026.11.14"
[vars]
packaging_state_lock = "phase5a-consumer"
[settings.task]
run_auto_install = false
[task_config]
includes = ["{toolkit}/.mise/tasks"]
[tasks.nested]
alias = "env-test"
run = ["mise run --raw cwd-check", "mise run --raw --skip-tools py:sync --dev"]
[tasks.cwd-check]
run = "pwd"
[tasks."py:lint"]
run = "printf 'local lint override\\n'"
"""
    )
    env = task_env(
        toolkit,
        MISE_STATE_DIR=str(toolkit.parent / "mise-state"),
        MISE_CONFIG_DIR=str(toolkit.parent / "mise-config"),
        MISE_DATA_DIR=str(toolkit.parent / "mise-data"),
        MISE_CACHE_DIR=str(toolkit.parent / "mise-cache"),
        MISE_TRUSTED_CONFIG_PATHS=str(consumer),
        MISE_OFFLINE="true",
    )
    # The first executable in the consumer's PATH is delegated to real mise
    # except for the pinned-uv lookup, where it routes to our offline fixture.
    fake_mise = toolkit / "bin/mise"
    fake_mise.write_text(
        fake_mise.read_text().replace(
            "#!/bin/sh\n", f'#!/bin/sh\n[ "$1" = "-C" ] || exec "{mise}" "$@"\n'
        )
    )
    help_result = invoke(mise, "run", "py:sync", "--help", env=env, cwd=invocation)
    assert help_result.returncode == 0, help_result.stderr
    assert b"[--dev] [--rebuild]" in help_result.stdout
    result = invoke(mise, "run", "--raw", "env-test", env=env, cwd=invocation)
    assert result.returncode == 0, result.stderr
    assert os.fsencode(consumer) in result.stdout
    assert (
        json.loads((toolkit / ".venv/.toolkit-ready").read_text())["profile"] == "dev"
    )
    assert not list((consumer / ".venv").iterdir())
    lint = invoke(mise, "run", "py:lint", env=env, cwd=invocation)
    assert lint.returncode == 0 and lint.stdout == b"local lint override\n"
