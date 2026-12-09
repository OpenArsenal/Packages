"""Run the packaging performance baseline against a disposable copy of HEAD."""

import argparse
import io
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import tarfile
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECIPES, INSTALLED, UPSTREAM = 155, 32, 8


def capture(*args, **kwargs):
    result = subprocess.run(
        args, check=False, stdout=subprocess.PIPE, text=True, **kwargs
    )
    if result.returncode:
        raise SystemExit(
            f"{shlex.join(map(str, args))} failed ({result.returncode})\n{result.stdout}"
        )
    return result.stdout


def timing(times):
    return {
        "median_ms": round(statistics.median(times) * 1000, 3),
        "samples_ms": [round(value * 1000, 3) for value in times],
    }


def member(tar, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    tar.addfile(entry, io.BytesIO(data))


def fixture(work, scratch):
    recipes, archives, db, native_root, bin_dir = (
        scratch / name for name in ("recipes", "archives", "db", "root", "bin")
    )
    for path in (
        recipes,
        archives,
        db / "sync",
        db / "local",
        native_root,
        bin_dir,
        scratch / "gnupg",
        scratch / "pacman-cache",
    ):
        path.mkdir(parents=True)
    (db / "local/ALPM_DB_VERSION").write_text("9\n")
    names = [f"bench-{i:03d}" for i in range(RECIPES)]
    for i, name in enumerate(names):
        path = recipes / name
        path.mkdir()
        (path / "PKGBUILD").write_text(f"pkgname={name}\npkgver=1.0\npkgrel=1\n")
        dependency = f"\tdepends = {names[i - 1]}>=1.0\n" if i > RECIPES - 12 else ""
        (path / ".SRCINFO").write_text(
            f"pkgbase = {name}\n\tpkgver = 1.0\n\tpkgrel = 1\n\tarch = any\n"
            f"{dependency}\npkgname = {name}\n"
        )
        if INSTALLED <= i < INSTALLED + UPSTREAM:
            (path / ".nvchecker.toml").write_text(
                f'[{name}]\nsource = "manual"\nmanual = "1.0"\n'
            )

    # Start publication inspection with two real archives per installed name.
    for name in names[:INSTALLED]:
        for version in ("1.0-1", "2.0-1"):
            package = archives / f"{name}-{version}-any.pkg.tar.gz"
            with tarfile.open(package, "w:gz") as tar:
                member(
                    tar,
                    ".PKGINFO",
                    f"pkgname = {name}\npkgver = {version}\narch = any\n".encode(),
                )
    database = db / "sync/bench.db"
    with tarfile.open(database, "w:gz") as tar:
        for name in names[:INSTALLED]:
            stem = f"{name}-1.0-1"
            desc = f"%NAME%\n{name}\n\n%VERSION%\n1.0-1\n\n%PACKAGER%\nBenchmark\n\n"
            local = db / "local" / stem
            local.mkdir()
            (local / "desc").write_text(desc)
            (local / "files").write_text("%FILES%\n")
            member(
                tar,
                f"{stem}/desc",
                (desc + f"%FILENAME%\n{stem}-any.pkg.tar.gz\n\n").encode(),
            )

    conf = scratch / "pacman.conf"
    conf.write_text(
        f"[options]\nArchitecture = x86_64\nRootDir = {native_root}\nDBPath = {db}\n"
        f"GPGDir = {scratch / 'gnupg'}\nCacheDir = {scratch / 'pacman-cache'}\n"
        f"LogFile = {scratch / 'pacman.log'}\nSigLevel = Never\n"
        "[bench]\nServer = file:///unused\n"
    )
    # Real queries against the private DB. Reject other invocations from tasks.
    for name, allowed in (
        ("pacman", "-Sl|-Q|-Qi|-Si|-Qp"),
        ("pacman-conf", "DBPath|RootDir|Architecture|SigLevel|--repo-list|--repo"),
    ):
        wrapper = bin_dir / name
        wrapper.write_text(
            f'#!/bin/sh\ncase "$1" in\n  {allowed}) '
            f'exec /usr/bin/{name} --config {shlex.quote(str(conf))} "$@" ;;\n'
            "  *) exit 97 ;;\nesac\n"
        )
        wrapper.chmod(0o755)
    for name in ("home", "tmp"):
        (scratch / name).mkdir()
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(scratch / "home"),
        "TMPDIR": str(scratch / "tmp"),
        "HYPOTHESIS_STORAGE_DIRECTORY": str(scratch / "hypothesis"),
        "MISE_CACHE_DIR": str(scratch / "mise-cache"),
        "MISE_CONFIG_DIR": str(scratch / "mise-config"),
        "MISE_DATA_DIR": str(scratch / "mise-data"),
        "MISE_STATE_DIR": str(scratch / "mise-state"),
        "MISE_TRUSTED_CONFIG_PATHS": str(work),
        "MISE_OFFLINE": "true",
        "MISE_COLOR": "false",
        "GIT_CONFIG_NOSYSTEM": "1",
        "LC_ALL": "C",
        "TZ": "UTC",
        "PACKAGES_DIR": str(recipes),
        "PACKAGES_FILE": str(scratch / "selection"),
        "REPO_NAME": "bench",
        "REPO_BASE": str(scratch),
        "REPO_DIR": str(archives),
        "REPO_DB": str(database),
        "CHROOT_DIR": str(scratch / "chroot"),
        "PKGDEST": str(archives),
    }


def trace_counts(path):
    pending = {}
    files = Counter()
    execs = Counter()
    processes = 0
    with path.open() as stream:
        for line in stream:
            pid, _, body = line.partition(" ")
            body = body.strip()
            if body.endswith("<unfinished ...>"):
                pending[pid] = body.removesuffix("<unfinished ...>")
                continue
            if body.startswith("<..."):
                body = pending.pop(pid) + body.split(" resumed>", 1)[1]
            match = re.match(r"(\w+)\((.*)\)\s+=\s+(\S+)", body)
            if not match:
                continue
            call, args, result = match.groups()
            if call in {"execve", "execveat"}:
                if result == "0":
                    executable = args.split('"', 2)[1]
                    execs[Path(executable).name] += 1
            elif call in {"clone", "clone3", "fork", "vfork"}:
                processes += int(result.isdecimal() and "CLONE_THREAD" not in args)
            else:
                files[call] += 1
    if not execs:
        raise ValueError(f"no successful execs decoded from {path}")
    return {
        "child_processes": processes,
        "successful_execs": dict(execs.most_common()),
        "path_and_directory_syscalls": dict(files.most_common()),
    }


def benchmark(args, work, env, mise, hyperfine, strace):
    out = args.output
    run = (mise, "run", "--skip-tools")
    python = work / ".venv/bin/python"
    cases = {
        "mise-startup": ((mise, "tasks", "--no-global"), None, {}),
        "plan": (
            (*run, "pkg:plan", f"bench-{RECIPES - 1:03d}"),
            (".mise/lib/pkg/build.py", "plan", "false", f"bench-{RECIPES - 1:03d}"),
            {},
        ),
        "installed": (
            (*run, "pkg:select-installed", "--dry-run"),
            (".mise/lib/pkg/installed_selection.py",),
            {"usage_dry_run": "true"},
        ),
        "archives": (
            (*run, "repo:update", "--dry-run"),
            (".mise/lib/repo/publication.py",),
            {"usage_dry_run": "true"},
        ),
        "upstream": ((*run, "pkg:update", "--json", "--verbose"), None, {}),
    }
    per_run_cache = [
        env[name]
        for name in ("MISE_CACHE_DIR", "MISE_STATE_DIR", "HYPOTHESIS_STORAGE_DIRECTORY")
    ]
    prepare = shlex.join(["rm", "-rf", "--", *per_run_cache])

    def cold_cache():
        for directory in map(Path, per_run_cache):
            if directory.exists():
                shutil.rmtree(directory)

    context = {"cwd": work, "env": env}
    check = {
        "mise-startup": lambda s: "pkg:plan" in s,
        "plan": lambda s: (
            [line.split("\t")[0] for line in s.splitlines()]
            == [f"bench-{i:03d}" for i in range(RECIPES - 12, RECIPES)]
        ),
        "installed": lambda s: (
            s.splitlines() == [f"bench-{i:03d}" for i in range(INSTALLED)]
        ),
        "archives": lambda s: (
            s.splitlines()
            == [
                f"{env['REPO_DIR']}/bench-{i:03d}-2.0-1-any.pkg.tar.gz"
                for i in range(INSTALLED)
            ]
        ),
        "upstream": lambda s: (
            [
                (row["pkgbase"], row["status"], row["out_of_date"])
                for row in json.loads(s)
            ]
            == [
                (f"bench-{i:03d}", "success", False)
                for i in range(INSTALLED, INSTALLED + UPSTREAM)
            ]
        ),
    }
    results = {}
    for name, (command, profile, flags) in cases.items():
        print(f"Benchmarking {name}", flush=True)
        stdout = capture(*command, **context)
        if not check[name](stdout):
            raise SystemExit(f"{name} did not exercise the expected fixture:\n{stdout}")
        result = results[name] = {}
        for cache in ("warm", "cold"):
            if hyperfine:
                export = out / f"{name}-{cache}.json"
                setup = ["--warmup", "2"] if cache == "warm" else ["--prepare", prepare]
                subprocess.run(
                    [
                        hyperfine,
                        "--runs",
                        str(args.runs),
                        *setup,
                        "--export-json",
                        export,
                        shlex.join(map(str, command)),
                    ],
                    check=True,
                    **context,
                )
                row = json.loads(export.read_text())["results"][0]
                times = row.get("times")
                if times is None:  # Hyperfine 2 uses per-metric measurements.
                    times = [
                        sample["time_wall_clock"]["value"]
                        for sample in row["measurements"]
                    ]
            else:
                times = []
                for _ in range(args.runs + (2 if cache == "warm" else 0)):
                    if cache == "cold":
                        cold_cache()
                    start = time.perf_counter()
                    subprocess.run(
                        command,
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        **context,
                    )
                    times.append(time.perf_counter() - start)
                times = times[-args.runs :]
            result[cache] = timing(times)
        if strace:
            capture(*command, **context)
            trace = out / f"{name}.strace"
            subprocess.run(
                [
                    strace,
                    "-f",
                    "-qq",
                    "-e",
                    "trace=clone,clone3,fork,vfork,%file,getdents,getdents64",
                    "-o",
                    trace,
                    *command,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                **context,
            )
            result["strace"] = trace_counts(trace)
        if profile:
            subprocess.run(
                [python, "-IB", "-m", "cProfile", "-o", out / f"{name}.prof", *profile],
                check=True,
                stdout=subprocess.DEVNULL,
                cwd=work,
                env=env | flags,
            )

    subprocess.run(
        [
            python,
            "-IB",
            "-m",
            "cProfile",
            "-o",
            out / "binding.prof",
            ".mise/lib/packaging_env.py",
            "binding",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        **context,
    )
    # The real timeout contract alone takes 31 s. Time one full pass per cache
    # state, collecting pytest's breakdown in the same runs.
    test_env = {
        key: value
        for key, value in env.items()
        if not key.startswith(("PACKAGES_", "REPO_", "CHROOT_")) and key != "PKGDEST"
    } | {"PATH": "/usr/bin:/bin", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    results["pytest"] = {}
    cold_cache()
    for cache in ("cold", "warm"):
        print(f"Benchmarking pytest ({cache})", flush=True)
        durations = out / f"pytest-durations-{cache}.txt"
        with durations.open("w") as log:
            start = time.perf_counter()
            test = subprocess.run(
                [
                    python,
                    "-IB",
                    "-m",
                    "pytest",
                    "-c",
                    "pyproject.toml",
                    "-p",
                    "no:cacheprovider",
                    f"--basetemp={work.parent / 'pytest'}",
                    "--durations=15",
                    "tests/packaging-python",
                ],
                check=False,
                cwd=work,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=test_env,
            )
            results["pytest"][cache] = timing([time.perf_counter() - start]) | {
                "exit_code": test.returncode,
            }
        if test.returncode:
            print(f"pytest failed ({test.returncode}); see {durations}", flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="new directory for benchmark artifacts"
    )
    parser.add_argument(
        "--runs", type=int, default=5, help="non-pytest samples per cache state"
    )
    parser.add_argument(
        "--hyperfine", action="store_true", help="use hyperfine for timing"
    )
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs must be at least 2")
    args.output = args.output.resolve()
    args.output.mkdir()
    mise = shutil.which("mise")
    if not mise:
        parser.error("mise must be installed")
    hyperfine = shutil.which("hyperfine") if args.hyperfine else None
    if args.hyperfine and not hyperfine:
        parser.error("--hyperfine requires hyperfine on PATH")
    strace = shutil.which("strace")
    if (
        strace
        and subprocess.run(
            [strace, "-o", os.devnull, "/usr/bin/true"],
            check=False,
            capture_output=True,
        ).returncode
    ):
        print("strace unavailable: ptrace probe failed", flush=True)
        strace = None
    with tempfile.TemporaryDirectory(prefix="packages-perf-") as tmp:
        scratch = Path(tmp)
        work = scratch / "checkout"
        revision = capture("git", "-C", ROOT, "rev-parse", "HEAD").strip()
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "clone",
                "--shared",
                "--quiet",
                "--no-checkout",
                "--",
                ROOT,
                work,
            ],
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                work,
                "-c",
                "core.hooksPath=/dev/null",
                "checkout",
                "--quiet",
                "--detach",
                revision,
            ],
            check=True,
        )
        shutil.copytree(ROOT / ".venv", work / ".venv", symlinks=True)
        env = fixture(work, scratch)
        result = {
            "revision": revision,
            "timer": capture(hyperfine, "--version").strip()
            if hyperfine
            else "perf_counter",
            "strace": capture(strace, "--version").splitlines()[0] if strace else None,
            "cases": benchmark(args, work, env, mise, hyperfine, strace),
        }
        if Path(env["PACKAGES_FILE"]).exists():
            raise SystemExit("dry run wrote the selection")
    (args.output / "baseline.json").write_text(json.dumps(result, indent=2) + "\n")
    if any(row["exit_code"] for row in result["cases"]["pytest"].values()):
        raise SystemExit("pytest failed; measurements and failure logs were saved")


if __name__ == "__main__":
    main()
