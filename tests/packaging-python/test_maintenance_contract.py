# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay a Git-identified maintenance reference with controlled native inputs."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "tests/fixtures/phase6-maintenance"
CASES = {
    "codec": ("exact", "symlink", "fallback", "partial", "decode", "latest", "noop"),
    "recipe": ("release", "list", "mixed", "apply", "defer"),
    "aur": ("import", "auto", "forced"),
}
CODEC = """_ffmpeg_pkgver=8.1.1
_chromium_version=1.2.3.1
_chromium_ffmpeg_ref=0000000000000000000000000000000000000000
pkgrel=3
sha256sums=('old')
"""


def prepare(root, workflow, case, toolkit):
    commands = root / "bin"
    commands.mkdir()
    for cmd in (
        "git",
        "pacman",
        "pkgctl",
        "makepkg",
        "nvchecker",
        "curl",
        "updpkgsums",
        "vercmp",
    ):
        (commands / cmd).symlink_to(REFERENCE / "mock-native")
    packages = root / "packages"
    packages.mkdir()
    scratch = root / "scratch"
    scratch.mkdir()
    env = {
        **os.environ,
        "PATH": f"{commands}:/usr/bin",
        "LC_ALL": "C",
        "FIXTURE": str(root),
        "TMPDIR": str(scratch),
        "CASE": case,
        "PACKAGES_DIR": str(packages),
        "PACKAGES_FILE": str(root / "requests"),
        "REPO_DIR": "",
        "XDG_CONFIG_HOME": str(root / "xdg"),
    }
    env = {key: value for key, value in env.items() if not key.startswith("usage_")}
    if workflow == "codec":
        directory = packages / "chromium-ffmpeg"
        directory.mkdir()
        recipe = directory / "PKGBUILD"
        recipe.write_text(CODEC)
        recipe.chmod(0o751)
        (directory / ".nvchecker.toml").touch()
        (directory / ".SRCINFO").write_bytes(b"old info\n")
        if case == "symlink":
            recipe.rename(directory / "original")
            recipe.symlink_to("original")
        wrapper = directory / "update-ffmpeg-ref.sh"
        wrapper.write_bytes(
            (toolkit / "packages/chromium-ffmpeg/update-ffmpeg-ref.sh").read_bytes()
        )
        (root / ".mise").symlink_to(toolkit / ".mise")
        if case == "noop":
            recipe.write_text(
                CODEC.replace("1.2.3.1", "1.2.3.2")
                .replace("0" * 40, "ab" * 20)
                .replace("pkgrel=3", "pkgrel=1")
                .replace("('old')", "('fixture')")
            )
            (directory / ".SRCINFO").write_text(
                "pkgbase = chromium-ffmpeg\n\tpkgver = 8.1.1_1.2.3.2\n\tpkgrel = 1\n\tsource = "
                + "ab" * 20
                + "\npkgname = chromium-ffmpeg\n"
            )
        args = ["--latest"] if case in {"latest", "noop"} else ["1.2.3.2", str(recipe)]
        return ["bash", str(wrapper), *args], env
    if workflow == "aur":
        if case == "forced":
            (packages / "demo").mkdir()
            (packages / "demo/original").touch()
        env.update(usage_packages="demo", usage_force=str(case == "forced").lower())
        return [toolkit / ".mise/tasks/aur/import"], env
    if case == "defer" and toolkit != REFERENCE:
        # Real pacman resolves a missing target in a disposable initialized DB.
        # The FIFO records argv from inside the kernel's read-only view.
        import tarfile

        db = root / "database"
        (db / "local").mkdir(parents=True)
        (db / "local/ALPM_DB_VERSION").write_text("9\n")
        (db / "sync").mkdir()
        with tarfile.open(db / "sync/test.db", "w:gz"):
            pass
        conf = root / "pacman.conf"
        conf.write_text(f"[options]\nDBPath = {db}\nSigLevel = Never\n[test]\n")
        for binary in ("pacman", "pacman-conf"):
            command = commands / binary
            command.unlink(missing_ok=True)
            command.write_text(
                "#!/usr/bin/python3 -IB\nimport os, sys, json\nfrom pathlib import Path\n"
                "p = Path(os.environ['FIXTURE'])\na = sys.argv[1:]\n"
                + (
                    "assert a[0:2] == ['--dbpath', str(p/'database')] and a[2] == '--gpgdir'\n"
                    "with (p/'calls').open('a') as log: print(json.dumps(['pacman', a[4:], os.getcwd()]), file=log)\n"
                    if binary == "pacman"
                    else ""
                )
                + f"os.execv('/usr/bin/{binary}', ['{binary}', '--config', str(p/'pacman.conf'), *a])\n"
            )
            command.chmod(0o755)
    for name in ("demo", "git-pkg") if case == "mixed" else ("demo",):
        directory = packages / name
        directory.mkdir()
        (directory / "PKGBUILD").write_text("pkgver=1\n")
        (directory / ".nvchecker.toml").write_text(
            f"[{name}]\n"
            + (
                'source="git"\nuse_commit=true\n'
                if name == "git-pkg"
                else 'source="github"\n'
            )
        )
    env.update(
        usage_apply=str(case in {"apply", "defer"}).lower(),
        usage_list_outdated=str(case == "list").lower(),
    )
    return [toolkit / ".mise/tasks/pkg/update"], env


def replay(root, workflow, case, toolkit):
    args, env = prepare(root, workflow, case, toolkit)
    fifo = workflow == "recipe" and case == "defer" and toolkit != REFERENCE
    if fifo:
        os.mkfifo(root / "calls")
        fd = os.open(root / "calls", os.O_RDWR | os.O_NONBLOCK)
    try:
        result = subprocess.run(
            args, check=False, cwd=root, env=env, capture_output=True, timeout=15
        )
        if fifo:
            try:
                calls = os.read(fd, 65536).decode()
            except BlockingIOError:
                calls = ""
        else:
            calls = (root / "calls").read_text() if (root / "calls").exists() else ""
    finally:
        if fifo:
            os.close(fd)

    def normalize(s):
        s = s.replace(str(root), "<fixture>")
        return re.sub(
            r"(\.import\.|/scratch/(?:tmp\.|codec-sync-))[^/\s\x22]+", r"\1<TMP>", s
        )

    tree = {}
    for entry in sorted((root / "packages").rglob("*")):
        if entry.name == "update-ffmpeg-ref.sh":
            continue
        mode = entry.lstat().st_mode
        data = (
            os.readlink(entry)
            if stat.S_ISLNK(mode)
            else entry.read_text()
            if stat.S_ISREG(mode)
            else None
        )
        tree[str(entry.relative_to(root))] = [mode, data]
    assert not (root / "executed").exists()
    return {
        "status": result.returncode,
        "stdout": normalize(result.stdout.decode()),
        "stderr": normalize(result.stderr.decode()),
        "calls": [json.loads(normalize(line)) for line in calls.splitlines()],
        "tree": tree,
    }


@pytest.mark.parametrize(
    ("workflow", "case"), [(w, c) for w, cases in CASES.items() for c in cases]
)
def test_reference(tmp_path, workflow, case):
    expected = json.loads((REFERENCE / "observations.json").read_text())
    assert replay(tmp_path, workflow, case, REFERENCE) == expected[f"{workflow}/{case}"]


@pytest.mark.parametrize(
    ("workflow", "case"), [(w, c) for w in CASES for c in CASES[w]]
)
def test_candidate(tmp_path, workflow, case):
    expected = json.loads((REFERENCE / "observations.json").read_text())
    assert replay(tmp_path, workflow, case, ROOT) == expected[f"{workflow}/{case}"]


def test_consumer_maintenance_lock_and_isolation(tmp_path):
    import time

    _, env = prepare(tmp_path, "recipe", "release", ROOT)
    pkgctl = tmp_path / "bin/pkgctl"
    pkgctl.unlink()
    pkgctl.write_text(
        '#!/usr/bin/bash\n[[ $# == 4 && $1 == version && $2 == check && $3 == --json && $4 == "$PACKAGES_DIR/demo" ]] || exit 83\ntouch "$FIXTURE/checked"\necho \'[]\'\n'
    )
    pkgctl.chmod(0o755)
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    env.update(
        PYTHONPATH=str(consumer),
        VIRTUAL_ENV=str(consumer / "foreign"),
        MISE_OFFLINE="true",
        MISE_TRUSTED_CONFIG_PATHS=str(consumer),
    )
    for scope in ("CONFIG", "DATA", "CACHE", "STATE"):
        env["MISE_" + scope + "_DIR"] = str(tmp_path / scope)
    for name in (
        "catalog",
        "update",
        "packaging_env",
        "import_recipe",
        "toolz",
        "pyalpm",
    ):
        (consumer / (name + ".py")).write_text(
            "raise RuntimeError('foreign module loaded')"
        )
    (consumer / "mise.toml").write_text(
        f'[task_config]\nincludes=["{ROOT}/.mise/tasks"]\n[vars]\npackaging_state_lock="isolated-maintenance"\n[tasks.hold]\nlock="{{{{ vars.packaging_state_lock }}}}"\nrun="touch ready && while [ ! -f release ]; do sleep 0.02; done"\n'
    )
    cli = ["mise", "run", "--skip-tools"]
    jobs = []
    try:
        holder = subprocess.Popen([*cli, "hold"], cwd=consumer, env=env)
        jobs.append(holder)
        deadline = time.monotonic() + 10
        while not (consumer / "ready").exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        for task in (["update", "--json", "demo"], ["aur:import", "fresh"]):
            jobs.append(
                subprocess.Popen(
                    [*cli, *task],
                    cwd=consumer,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            )
        time.sleep(0.3)
        assert all(job.poll() is None for job in jobs)
        assert not (tmp_path / "calls").exists()
    finally:
        (consumer / "release").touch()
        for job in jobs:
            try:
                job.wait(timeout=20)
            except subprocess.TimeoutExpired:
                job.kill()
                job.wait()
    assert jobs[1].returncode == 0
    assert jobs[1].stdout.read() == b"[]\n"
    assert (tmp_path / "checked").is_file()
    assert jobs[2].returncode == 0 and (tmp_path / "packages/fresh/PKGBUILD").is_file()
