#!/usr/bin/python3 -IB
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay Phase 9 against a prepared detached clone named toolkit."""

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent
PIN = "d2523add2713d53943d205261116f902b06dd1e4"
TASK = [os.environ.get("PHASE9_MISE", "/usr/bin/mise"), "run", "--skip-tools"]


def tar(path, files):
    with tarfile.open(path, "w:gz") as stream:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            stream.addfile(entry, io.BytesIO(data))


def desc(name, url="https://example.invalid", *, local=False):
    filename = "" if local else f"%FILENAME%\n{name}-1-1-any.pkg.tar.gz\n\n"
    return (
        f"%NAME%\n{name}\n\n%VERSION%\n1-1\n\n%ARCH%\nany\n\n"
        f"%PACKAGER%\nFixture Builder\n\n{filename}"
        f"%URL%\n{url}\n\n"
    ).encode()


def recipe(path, name, dependencies=()):
    path.mkdir()
    (path / "PKGBUILD").write_text(
        f"pkgname={name}\npkgver=1\npkgrel=1\narch=(any)\n"
        f"depends=({shlex.join(dependencies)})\n"
    )
    (path / ".SRCINFO").write_text(
        f"pkgbase = {name}\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\n"
        + "".join(f"\tdepends = {dep}\n" for dep in dependencies)
        + f"\npkgname = {name}\n"
    )


def make_consumer(root, name, toolkit, lock="phase9-shared", resource=None):
    checkout = root / name
    checkout.mkdir()
    config = (
        (FIXTURE / "mise.toml")
        .read_text()
        .replace("../toolkit/", f"../{toolkit.name}/")
    )
    config = config.replace("phase9-shared", lock)
    if resource:
        (checkout / "resources").symlink_to(resource, target_is_directory=True)
    else:
        resource = checkout / "resources"
        archives = resource / "archives"
        archives.mkdir(parents=True)
        for pkg in ("published-app", "retired", "orphan"):
            tar(
                archives / f"{pkg}-1-1-any.pkg.tar.gz",
                {".PKGINFO": f"pkgname = {pkg}\npkgver = 1-1\narch = any\n".encode()},
            )
        tar(
            archives / "satellite.db.tar.gz",
            {f"{pkg}-1-1/desc": desc(pkg) for pkg in ("published-app", "retired")},
        )
        db = resource / "host"
        local = db / "local/published-app-1-1"
        local.mkdir(parents=True)
        (local / "desc").write_bytes(desc("published-app", local=True))
        (local / "files").touch()
        (local.parent / "ALPM_DB_VERSION").write_text("9\n")
        sync = db / "sync"
        sync.mkdir()
        tar(
            sync / "satellite.db",
            {
                f"{pkg}-1-1/desc": desc(pkg, url="")
                for pkg in ("published-app", "external-runtime")
            },
        )
        (resource / "root").mkdir()
        (resource / "pacman.conf").write_text(
            f"[options]\nRootDir = {resource}/root\nDBPath = {db}\n"
            "Architecture = x86_64\nSigLevel = Never\n[satellite]\n"
        )
        chroot = resource / "chroots/build-root/root/etc"
        chroot.mkdir(parents=True)
        (chroot / "pacman.conf").write_text("[options]\n")
    (checkout / "mise.toml").write_text(config)
    sources = checkout / "recipe sources"
    sources.mkdir()
    recipe(
        sources / "app source",
        "satellite-app",
        ("satellite-lib>=1", "external-runtime"),
    )
    recipe(sources / "lib source", "satellite-lib")
    recipe(sources / "installed source", "published-app")
    for dest in ("fixture-client", "second"):
        recipe(sources / dest, dest, ("fixture-runtime=1",))
        (sources / dest / ".nvchecker.toml").write_text(
            f'[{dest}]\nsource = "github"\nrepo = "example/demo"\n'
        )
    (checkout / "requested.txt").write_bytes(b"# from the consumer\r\napp source\r\n")
    subprocess.run(["/usr/bin/git", "init", "-q", checkout], check=True)
    subprocess.run(
        ["/usr/bin/git", "add", "mise.toml", "requested.txt", "recipe sources"],
        cwd=checkout,
        check=True,
    )
    return checkout


def snapshot(*paths):
    return {
        path: (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
        for base in paths
        for path in (base, *base.rglob("*"))
        if path.name != "calls.jsonl"
    }


def main(root, pin):
    assert os.geteuid() != 0, "run as a non-root user"
    toolkit = root / "toolkit"
    assert (
        subprocess.check_output(
            ["/usr/bin/git", "-C", toolkit, "rev-parse", "HEAD"], text=True
        ).strip()
        == pin
    )
    assert (toolkit / ".venv/.toolkit-ready").is_file(), (
        "run py:sync in the fixture clone"
    )
    unready = root / "unready"
    subprocess.run(
        ["/usr/bin/git", "clone", "-q", "--no-local", toolkit, unready], check=True
    )
    primary = make_consumer(root, "consumer", toolkit)
    resource = primary / "resources"
    other = make_consumer(root, "independent", toolkit, "phase9-independent")
    waiter = make_consumer(root, "waiter", toolkit, resource=resource)
    cold = make_consumer(root, "cold", unready)
    binary = root / "bin"
    binary.mkdir()
    for name in (
        "pacman",
        "pacman-conf",
        "pkgctl",
        "makepkg",
        "sudo",
        "paccache",
        "repo-add",
        "repo-remove",
    ):
        (binary / name).symlink_to(FIXTURE / "native")
    # Poison the consumer's Python paths. A production worker must use the toolkit's env.
    (primary / ".venv/bin").mkdir(parents=True)
    (primary / ".venv/bin/python").symlink_to("/usr/bin/false")
    (primary / "pyalpm.py").write_text(
        "raise RuntimeError('consumer module imported')\n"
    )
    env = {
        "PATH": f"{binary}:{Path(TASK[0]).parent}:/usr/bin",
        "HOME": str(root / "home"),
        "MISE_TRUSTED_CONFIG_PATHS": str(root),
        "MISE_STATE_DIR": str(root / "state"),
        "MISE_CACHE_DIR": str(root / "cache"),
        "MISE_CONFIG_DIR": str(root / "config"),
        "MISE_DATA_DIR": str(root / "data"),
        "MISE_OFFLINE": "true",
        "LC_ALL": "C",
        "FIXTURE_ROOT": str(root),
        "PYTHONPATH": str(primary),
        "VIRTUAL_ENV": str(primary / ".venv"),
    }
    (root / "home").mkdir()
    trace = []

    def environment(checkout):
        return {**env, "FIXTURE_RESOURCES": str(checkout / "resources")}

    def observe(cwd, args, rc, stdout, stderr):
        def normalize(value):
            return value.replace(str(root), "<fixture>")

        trace.append(
            {
                "cwd": normalize(str(cwd)),
                "argv": args,
                "status": rc,
                "stdout": normalize(stdout),
                "stderr": normalize(stderr),
            }
        )
        (root / "observations.json").write_text(json.dumps(trace, indent=2) + "\n")

    def run(checkout, *args, cwd=None, status=0, mise=TASK):
        cwd = cwd or checkout
        result = subprocess.run(
            [*mise, *args],
            cwd=cwd,
            env=environment(checkout),
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        observe(
            cwd,
            [Path(mise[0]).name, *mise[1:], *args],
            result.returncode,
            result.stdout,
            result.stderr,
        )
        assert result.returncode == status, trace[-1]
        return result

    run(primary, "--version", mise=TASK[:1])
    sub = primary / "recipe sources/app source"
    for cwd in (primary, sub):
        run(primary, "tasks", "validate", cwd=cwd, mise=TASK[:1])
    hidden = run(primary, "tasks", "--hidden", "--name-only", mise=TASK[:1]).stdout
    assert "check-installed" not in hidden.splitlines(), (
        "consumer exclusion did not take effect"
    )

    repo = run(cold, "repo:config", cwd=cold / "recipe sources/app source")
    assert (
        repo.stdout
        == f"[satellite]\nSigLevel = Required TrustedOnly\nServer = file://{cold}/resources/archives\n"
    )
    assert (
        "Chroot already provisioned: "
        + str(primary / "resources/chroots/build-root/root")
        in run(
            primary,
            "chroot:create",
            cwd=sub,
        ).stdout
    )
    cold_resources = cold / "resources"
    before = snapshot(cold_resources, cold / "recipe sources", cold / "requested.txt")
    assert "missing .venv" in run(cold, "repo:maintain", status=1).stderr
    assert "missing .venv" in run(cold, "pkg:build-selected", status=1).stderr
    assert not (unready / ".venv").exists()
    (unready / ".venv/bin").mkdir(parents=True)
    (unready / ".venv/bin/python").symlink_to("/usr/bin/python")
    shutil.copy2(toolkit / ".venv/.toolkit-ready", unready / ".venv/.toolkit-ready")
    with (unready / "pyproject.toml").open("a") as stream:
        stream.write("\n# stale test input\n")
    assert (
        "dependency configuration changed"
        in run(cold, "repo:maintain", status=1).stderr
    )
    assert not (cold_resources / "calls.jsonl").exists()
    assert (
        snapshot(cold_resources, cold / "recipe sources", cold / "requested.txt")
        == before
    )

    expected = "".join(
        f"{name}\t{primary}/recipe sources/{name}\n"
        for name in ("lib source", "app source")
    )
    assert run(primary, "pkg:plan").stdout == expected
    assert run(primary, "pkg:plan", ".", cwd=sub).stdout == expected

    saved = primary / "requested.txt"
    original = saved.read_bytes()
    assert (
        run(primary, "pkg:select-installed", "--dry-run", cwd=sub).stdout
        == "installed source\n"
    )
    assert saved.read_bytes() == original
    assert (
        run(primary, "pkg:select-installed").stdout
        == f"Wrote 1 package(s) to {saved}\n"
    )
    assert saved.read_bytes() == b"installed source\n"
    assert run(primary, "pkg:build-selected").stdout == "No packages need building.\n"

    before = snapshot(resource)
    preview = run(primary, "repo:update", "--dry-run", "published-app", cwd=sub)
    assert preview.stdout == f"{resource}/archives/published-app-1-1-any.pkg.tar.gz\n"
    assert run(primary, "repo:clean", "--dry-run").stdout == "retired\n"
    assert (
        "orphan-1-1-any.pkg.tar.gz"
        in run(primary, "repo:prune", "--dry-run", cwd=sub).stdout
    )
    assert snapshot(resource) == before
    calls = resource / "calls.jsonl"
    logs = [json.loads(line) for line in calls.read_text().splitlines()]
    assert {entry[0] for entry in logs} == {"pacman", "paccache"}
    assert next(row for row in logs if row[0] == "paccache")[1] == str(primary)

    # Replay the same descriptor against the frozen reference or the approved fix.
    local = resource / "host/local/published-app-1-1/desc"
    local.write_bytes(desc("published-app", url="", local=True))
    if pin == PIN:
        assert (
            "incomplete installed package descriptor"
            in run(primary, "pkg:select-installed", status=1).stderr
        )
    else:
        assert (
            run(primary, "pkg:select-installed").stdout
            == f"Wrote 1 package(s) to {saved}\n"
        )
    assert saved.read_bytes() == b"installed source\n"
    before = snapshot(primary / "recipe sources", resource / "host")
    assert (
        "Deferred fixture-client: exact dependency unavailable: fixture-runtime=2"
        in run(
            primary,
            "pkg:update",
            "--apply",
            "fixture-client",
        ).stderr
    )
    assert snapshot(primary / "recipe sources", resource / "host") == before

    marker = resource / "host/local/ALPM_DB_VERSION"
    version = marker.read_bytes()
    marker.unlink()
    before = snapshot(primary / "recipe sources", resource / "host")
    inspected = len(calls.read_text().splitlines())
    failure = run(
        primary, "pkg:update", "--apply", "fixture-client", "second", status=1
    )
    assert "ALPM_DB_VERSION" in failure.stderr and "Deferred" not in failure.stderr
    assert [
        json.loads(line)[0] for line in calls.read_text().splitlines()[inspected:]
    ] == [
        "pkgctl",
        "makepkg",
    ]
    assert snapshot(primary / "recipe sources", resource / "host") == before
    marker.write_bytes(version)

    # Hold the outer lock in the *last* child. Use a symlink alias for the waiter.
    saved.write_bytes(original)

    def start(checkout, *args):
        path = root / f"{checkout.name}.stderr"
        with path.open("w") as stderr:
            proc = subprocess.Popen(
                [*TASK, *args],
                cwd=checkout,
                env=environment(checkout),
                text=True,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        return proc, path

    def await_barrier(proc, path, ready):
        for _ in range(2400):
            assert proc.poll() is None, path.read_text()
            if ready():
                return
            time.sleep(0.05)
        raise AssertionError(path.read_text())

    owner, owner_log = start(primary, "repo:maintain")
    blocked = None
    try:
        await_barrier(owner, owner_log, (resource / "held").exists)
        size = calls.stat().st_size
        blocked, blocked_log = start(waiter, "repo:prune", "--dry-run")
        await_barrier(
            blocked,
            blocked_log,
            lambda: "waiting for lock phase9-shared" in blocked_log.read_text(),
        )
        assert (
            "orphan-1-1-any.pkg.tar.gz" in run(other, "repo:prune", "--dry-run").stdout
        )
        assert blocked.poll() is None and calls.stat().st_size == size
    finally:
        (resource / "release").touch()
        for proc, path, cwd, args in (
            (owner, owner_log, primary, ["repo:maintain"]),
            (blocked, root / "waiter.stderr", waiter, ["repo:prune", "--dry-run"]),
        ):
            if proc:
                stdout, _ = proc.communicate(timeout=60)
                observe(
                    cwd,
                    ["mise", "run", "--skip-tools", *args],
                    proc.returncode,
                    stdout,
                    path.read_text(),
                )
    assert owner.returncode == blocked.returncode == 0
    assert str(waiter) in calls.read_text()
    (root / "calls.jsonl").write_text(calls.read_text().replace(str(root), "<fixture>"))
    print(f"Phase 9 replay passed. Observations in {root / 'observations.json'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2] if len(sys.argv) > 2 else PIN)
