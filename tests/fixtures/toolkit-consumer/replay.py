# SPDX-License-Identifier: GPL-3.0-or-later
"""Run one guarded consumer case in the lab created by qualify.sh."""

import io
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
import tomllib
from pathlib import Path

lab, version, start, binary = sys.argv[1:]
base = Path(lab).resolve()
baseline = "d154f5733725fd5966356af71a02fe8f21ddcb72"
case = base / f"matrix-{version}-{start}"
case.mkdir()
repo = case / "consumer"
tools = case / "bin"
tools.mkdir()
log = case / "observations.jsonl"
trace = case / "native.jsonl"
fetch = case / "fetch.jsonl"
home = case / "home"
home.mkdir()
env = {
    "PATH": f"{tools}:/usr/bin",
    "HOME": str(home),
    "MISE_STATE_DIR": str(case / "state"),
    "MISE_CONFIG_DIR": str(case / "config"),
    "MISE_CACHE_DIR": str(case / "cache"),
    "MISE_DATA_DIR": str(case / "data"),
    "CASE": str(case),
    "MISE_BIN": binary,
    "LC_ALL": "C.UTF-8",
    "COLUMNS": "400",
}
subprocess.run(
    ["/usr/bin/git", "clone", "-q", "--no-local", base / "consumer-template", repo],
    check=True,
    env=env,
)
recipe = repo / "recipes/my-app"
cwd = repo if start == "root" else recipe
config = repo / "mise.toml"
original = config.read_bytes()
cache = repo / ".toolkit"
old = cache / baseline
remote = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": f"url.{(base / 'upstream').as_uri()}.insteadOf",
    "GIT_CONFIG_VALUE_0": "https://github.com/OpenArsenal/Packages.git",
}


def executable(name, text):
    path = tools / name
    path.write_text(text)
    path.chmod(0o755)


executable(
    "mise",
    """#!/usr/bin/python3 -IB
import json, os, sys, time
from pathlib import Path
case = Path(os.environ["CASE"])
args = sys.argv[1:]
if args == ["run", "repo:create"] and (case / "arm-build").exists():
    with (case / "native.jsonl").open("a") as log:
        log.write(json.dumps(["barrier", os.getcwd(), os.environ.get("MISE_TASK_FILE"),
            Path(f"/proc/{os.getppid()}/cmdline").read_bytes().decode().split(chr(0))]) + chr(10))
    (case / "build-paused").touch()
    for _ in range(1200):
        if (case / "release-build").exists():
            break
        time.sleep(0.05)
    else:
        sys.exit(96)
os.execv(os.environ["MISE_BIN"], [os.environ["MISE_BIN"], *args])
""",
)
executable(
    "git",
    """#!/usr/bin/python3 -IB
import json, os, sys, time
from pathlib import Path
case = Path(os.environ["CASE"])
if "fetch" in sys.argv:
    with (case / "fetch.jsonl").open("a") as log:
        log.write(json.dumps(sys.argv[1:]) + chr(10))
    if (case / "deny-fetch").exists():
        sys.exit(95)
    if sys.argv[-1] == "refs/tags/interrupt-here":
        (case / "fetch-paused").touch()
        time.sleep(55)
        sys.exit(97)
os.execv("/usr/bin/git", ["/usr/bin/git", *sys.argv[1:]])
""",
)
executable(
    "makechrootpkg",
    """#!/usr/bin/python3 -IB
import json, os, sys
from pathlib import Path
with (Path(os.environ["CASE"]) / "native.jsonl").open("a") as log:
    log.write(json.dumps(["makechrootpkg", os.getcwd(), sys.argv[1:],
        os.environ["PKGDEST"], os.environ["LOGDEST"], os.environ["MISE_TASK_FILE"]]) + chr(10))
sys.exit(42)
""",
)
for program in (
    "sudo",
    "pacman",
    "mkarchroot",
    "arch-nspawn",
    "repo-add",
    "repo-remove",
    "paccache",
):
    executable(
        program,
        "#!/usr/bin/sh\necho UNEXPECTED HOST OR PUBLICATION COMMAND >&2\nexit 93\n",
    )


def observe(result, args, at, expect):
    with log.open("a") as out:
        out.write(
            json.dumps(
                {
                    "args": args,
                    "cwd": str(at.relative_to(repo)),
                    "rc": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            + "\n"
        )
    assert (result.returncode == 0) == expect, (
        args,
        result.returncode,
        result.stdout,
        result.stderr,
    )
    assert "UNEXPECTED HOST OR PUBLICATION COMMAND" not in result.stderr
    return result.stdout + result.stderr


def run(*args, at=cwd, extra=None, expect=True):
    result = subprocess.run(
        ["mise", *args],
        env={**env, **(extra or {})},
        cwd=at,
        text=True,
        capture_output=True,
        check=False,
        timeout=65,
    )
    return observe(result, args, at, expect)


def background(*args, at=cwd, extra=None):
    return subprocess.Popen(
        ["mise", *args],
        env={**env, **(extra or {})},
        cwd=at,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


def collect(process, args, at, *, kill=False):
    if kill:
        os.killpg(process.pid, signal.SIGKILL)
    stdout, stderr = process.communicate(timeout=20)
    return observe(
        subprocess.CompletedProcess(args, process.returncode, stdout, stderr),
        args,
        at,
        False,
    )


def ready(path):
    for _ in range(300):
        if path.is_file():
            return
        time.sleep(0.05)
    raise AssertionError(f"marker missing: {path}")


def current_pin():
    return tomllib.loads(config.read_text())["vars"]["toolkit_sha"]


def git(*args):
    return subprocess.check_output(
        ["/usr/bin/git", "-C", repo, *args], env=env, text=True
    ).strip()


assert run("--version").startswith(version)
assert not cache.exists() and not (repo / ".venv").exists()
# Explicit trust for the non-interactive runner. Do not pre-trust toolkit paths.
run("trust")
initial = run("tasks", "ls")
assert (
    "toolkit:sync" in initial
    and "toolkit:update" in initial
    and "pkg:build" not in initial
)
assert "<revision>" in run("run", "toolkit:update", "--help")
run("install")
assert not cache.exists()
assert "Verified toolkit" in run("run", "toolkit:sync")
assert git("check-ignore", str(old))
assert git("-C", old, "rev-parse", "HEAD") == baseline
assert not (old / ".venv").exists()
fetch_count = len(fetch.read_text().splitlines())
assert "Reusing toolkit" in run(
    "run", "toolkit:sync", at=recipe if cwd == repo else repo
)
assert len(fetch.read_text().splitlines()) == fetch_count == 1

archive = repo / "resources/archives"
chroot = repo / "resources/chroots/build-root"
archive.mkdir(parents=True)
(chroot / "root/etc").mkdir(parents=True)
(chroot / "root/etc/pacman.conf").write_text("[options]\n")
index = archive / "satellite.db.tar.gz"
(case / "deny-fetch").touch()

for at in (repo, recipe):
    listing = run("tasks", "ls", at=at)
    assert (
        "pkg:build" in listing
        and "repo:maintain" in listing
        and "check-installed" not in listing
    )
    help_text = run("run", "pkg:build", "--help", at=at)
    assert (
        "--force" in help_text
        and "[package]" in help_text
        and "invocation directory" in help_text
    )
    assert "--rebuild" in run("run", "py:sync", "--help", at=at)
    assert "OK" in run("run", "doctor", at=at)
    assert (
        f"[satellite]\nSigLevel = Required TrustedOnly\nServer = file://{archive}"
        in run("run", "repo:config", at=at)
    )
    assert str(chroot) in run("run", "chroot:create", at=at)
    assert "missing .venv" in run("run", "pkg:build", "my-app", at=at, expect=False)

assert len(fetch.read_text().splitlines()) == fetch_count
assert "Provisioning at" in run("run", "py:sync")
stamp = old / ".venv/.toolkit-ready"
old_stamp = stamp.read_bytes()
env_inode = stamp.stat().st_ino
assert "already ready" in run("run", "py:sync", at=recipe if cwd == repo else repo)
assert "my-app\t" + str(recipe) in run("run", "pkg:plan", at=repo)
assert "my-app\t" + str(recipe) in run("run", "pkg:plan", ".", at=recipe)
(case / "deny-fetch").unlink()

assert "couldn't find remote ref" in run(
    "run", "toolkit:update", "test-unknown-tag", extra=remote, expect=False
)
assert config.read_bytes() == original and stamp.read_bytes() == old_stamp
assert "my-app\t" in run("run", "pkg:plan")
interrupted = ("run", "toolkit:update", "interrupt-here")
process = background(*interrupted, extra=remote)
try:
    ready(case / "fetch-paused")
    assert "Another toolkit sync or update" in run("run", "toolkit:sync", expect=False)
finally:
    collect(process, interrupted, cwd, kill=True)
assert config.read_bytes() == original and stamp.stat().st_ino == env_inode
assert "my-app\t" in run("run", "pkg:plan")

dirty = old / "scratch-notes.txt"
dirty.write_text("Keep me.\n")
assert "dirty toolkit checkout" in run("run", "toolkit:sync", expect=False)
assert "dirty toolkit checkout" in run(
    "run", "toolkit:update", "test-v2", extra=remote, expect=False
)
assert dirty.read_text() == "Keep me.\n" and config.read_bytes() == original
assert stamp.stat().st_ino == env_inode
dirty.unlink()

assert "uv.lock" in run(
    "run", "toolkit:update", "test-bad-lock", extra=remote, expect=False
)
assert config.read_bytes() == original and stamp.stat().st_ino == env_inode
assert "my-app\t" in run("run", "pkg:plan")

# A missing sync must not fall back to the consumer's own py:sync.
parent_sync = b"""
[tasks."py:sync"]
run = 'touch "$CASE/parent-sync-ran"'
"""
config.write_bytes(original + parent_sync)
try:
    rejected = run(
        "run", "toolkit:update", "test-missing-sync", extra=remote, expect=False
    )
    assert "py:sync must resolve to the candidate's own task" in rejected
    missing_sha = subprocess.check_output(
        [
            "/usr/bin/git",
            "-C",
            base / "upstream",
            "rev-parse",
            "refs/tags/test-missing-sync",
        ],
        env=env,
        text=True,
    ).strip()
    missing = cache / missing_sha
    info = json.loads(run("-C", str(missing), "tasks", "info", "--json", "py:sync"))
    assert info["source"] == str(config)
    assert not (case / "parent-sync-ran").exists()
    assert config.read_bytes() == original + parent_sync
    assert stamp.stat().st_ino == env_inode
finally:
    config.write_bytes(original)
assert "my-app\t" in run("run", "pkg:plan")

# A candidate-owned task can return zero and leave an invalid readiness stamp.
assert "Python environment not ready" in run(
    "run", "toolkit:update", "test-fake-ready", extra=remote, expect=False
)
assert config.read_bytes() == original and stamp.stat().st_ino == env_inode
assert "my-app\t" in run("run", "pkg:plan")

# A real build has passed readiness and planning, but hasn't started its first nested mise.
(case / "arm-build").touch()
build = ("run", "pkg:build", "my-app") if cwd == repo else ("run", "pkg:build")
process = background(*build)
new = None
try:
    ready(case / "build-paused")
    assert "Toolkit pin:" in run("run", "toolkit:update", "test-v2", extra=remote)
    new = current_pin()
    successor = cache / new
    assert (
        new != baseline
        and len(new) == 40
        and git("-C", successor, "rev-parse", "HEAD") == new
    )
    diff = git("diff", "--", "mise.toml")
    assert f'-toolkit_sha = "{baseline}"' in diff and f'+toolkit_sha = "{new}"' in diff
    assert diff.count("\n+") == 2 and diff.count("\n-") == 2
    assert "(test upgrade)" in run("run", "pkg:build", "--help")
    assert (successor / ".venv/.toolkit-ready").is_file()
    assert stamp.stat().st_ino == env_inode
finally:
    (case / "release-build").touch()
    output = collect(process, build, cwd)
assert str(old / ".mise/tasks/repo/create") in output
assert str(old / ".mise/tasks/chroot/create") in output
assert str(chroot) in output and "makechrootpkg failed for: my-app (exit 42)" in output
barrier, native = map(json.loads, trace.read_text().splitlines())
assert barrier[2] == str(old / ".mise/tasks/pkg/build") and barrier[3][0] == str(
    old / ".venv/bin/python"
)
assert native[1] == str(recipe) and native[2][:2] == ["-r", str(chroot)]
assert native[3:6] == [
    str(archive),
    str(recipe / "logs"),
    str(old / ".mise/tasks/pkg/build"),
]
assert not index.exists()

(case / "deny-fetch").touch()
assert "already ready" in run("run", "py:sync")
assert "Reusing toolkit" in run("run", "toolkit:update", baseline)
assert config.read_bytes() == original and stamp.stat().st_ino == env_inode
assert "(test upgrade)" not in run("run", "pkg:build", "--help")
assert (successor / ".venv/.toolkit-ready").is_file()
assert git("status", "--porcelain") == ""

# Exact version already in the consumer's private index turns build into no work.
with tarfile.open(index, "w:gz") as stream:
    desc = (
        b"%NAME%\nmy-app\n\n%VERSION%\n1-1\n\n%FILENAME%\nmy-app-1-1-any.pkg.tar.gz\n\n"
    )
    member = tarfile.TarInfo("my-app-1-1/desc")
    member.size = len(desc)
    stream.addfile(member, io.BytesIO(desc))
assert "No packages need building." in run(*build)
assert git("status", "--porcelain") == ""
assert not (repo / ".venv").exists()
# A syntactically broken included TOML prevents even bootstrap discovery.
damaged = old / ".mise/tasks/repo/maintain.toml"
damaged_text = damaged.read_bytes() + b"\nthis is not valid TOML\n"
damaged.write_bytes(damaged_text)
blocked = run("run", "toolkit:sync", expect=False)
assert "Error parsing task file" in blocked and str(damaged) in blocked
assert config.read_bytes() == original and stamp.stat().st_ino == env_inode

# Active tasks have finished. Follow the operator guide's recovery at the root.
(case / "deny-fetch").unlink()
recovered = subprocess.run(
    [
        "/usr/bin/bash",
        "-eu",
        "-c",
        """
pin=$(/usr/bin/python3 -IB -c 'import tomllib; print(tomllib.load(open("mise.toml", "rb"))["vars"]["toolkit_sha"])')
[[ $pin =~ ^[0-9a-f]{40}$ ]]
saved=$(mktemp -d .toolkit/recovery.XXXXXXXX)
mv -- ".toolkit/$pin" "$saved/checkout"
printf 'Preserved damaged checkout at %s/checkout\n' "$saved"
mise run toolkit:sync
mise run py:sync
mise run pkg:plan
""",
    ],
    env=env,
    cwd=repo,
    text=True,
    capture_output=True,
    check=False,
    timeout=65,
)
observe(recovered, ["documented recovery"], repo, True)
saved = next(cache.glob("recovery.*/checkout"))
assert (saved / damaged.relative_to(old)).read_bytes() == damaged_text
assert (saved / stamp.relative_to(old)).read_bytes() == old_stamp
assert (saved / stamp.relative_to(old)).stat().st_ino == env_inode
assert (old / damaged.relative_to(old)).read_bytes() != damaged_text
assert stamp.is_file() and stamp.stat().st_ino != env_inode
assert git("-C", old, "rev-parse", "HEAD") == baseline
assert config.read_bytes() == original and git("status", "--porcelain") == ""
assert "No packages need building." in run(*build)

print(
    f"PASS {version} from {start}: {baseline} -> {new} -> {baseline} ({len(log.read_text().splitlines())} observations)"
)
