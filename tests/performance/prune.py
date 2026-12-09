"""Compare repository pruning before and after batching on disposable fixtures."""

import argparse
import hashlib
import json
import os
import pstats
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from baseline import ROOT, capture, fixture, member, timing, trace_counts

SOURCES = ("prune.py", "publication.py")


def archives(template, count):
    template.mkdir()
    removed = set()
    with tarfile.open(template / "bench.db", "w:gz") as db:
        for i in range(count // 8):
            name = f"bench-{i:04d}"

            old_link, old, retained, published = (
                f"{name}-{version}-1-any.pkg.tar.gz" for version in range(4)
            )

            def package(path, pkgname, version):
                with tarfile.open(template / path, "w:gz") as tar:
                    member(
                        tar,
                        ".PKGINFO",
                        f"pkgname = {pkgname}\npkgver = {version}-1\narch = any\n".encode(),
                    )

            backing = f"backing-{i}.pkg.tar.gz"
            middle = f"middle-{i}.pkg.tar.gz"
            package(backing, name, 3)
            (template / middle).symlink_to(backing)
            (template / published).symlink_to(middle)
            package(retained, name, 2)
            package(old, name, 1)
            (template / old_link).symlink_to(retained)
            (template / f"ignored-{i}-1-1-any.pkg.tar.gz").symlink_to("absent")
            orphan = f"orphan-{i}-1-1-any.pkg.tar.gz"
            package(orphan, f"orphan-{i}", 1)
            for archive in (old, orphan, backing):
                (template / (archive + ".sig")).write_text("fixture signature")
            (template / (published + ".sig")).symlink_to(backing + ".sig")
            removed.update(
                (
                    old_link,
                    old,
                    old + ".sig",
                    orphan,
                    orphan + ".sig",
                )
            )
            desc = f"%NAME%\n{name}\n\n%VERSION%\n3-1\n\n%FILENAME%\n{published}\n\n"
            member(db, f"{name}-3-1/desc", desc.encode())
    return removed


def manifest(directory):
    return {
        path.name: path.readlink() if path.is_symlink() else path.read_bytes()
        for path in directory.iterdir()
    }


def benchmark_case(runs, template, context, removed, mode, strace, output):
    env, work = context["env"], context["cwd"]
    repo = Path(env["REPO_DIR"])
    malformed = template / "orphan-0-1-1-any.pkg.tar.gz"
    if mode == "malformed":
        malformed.write_bytes(b"not a package\n")
    before = manifest(template)
    after = {name: data for name, data in before.items() if name not in removed}
    command = (shutil.which("mise"), "run", "--skip-tools", "repo:prune")
    invocation = (*command, "--dry-run" if mode == "preview" else "--quiet")
    status = int(mode == "malformed")
    preview = None

    def run(cmd, *, cold=False, profile=False):
        nonlocal preview
        shutil.copytree(template, repo, symlinks=True)
        if cold:
            for var in ("MISE_CACHE_DIR", "MISE_STATE_DIR"):
                shutil.rmtree(env[var], ignore_errors=True)
        start = time.perf_counter()
        result = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            timeout=60,
            **(
                context | {"env": env | {"usage_quiet": "true"}} if profile else context
            ),
        )
        elapsed = time.perf_counter() - start
        if result.returncode != status:
            raise ValueError(f"{mode}: {result.returncode}, {result.stderr!r}")
        if mode == "preview":
            names = [
                Path(line).name for line in os.fsdecode(result.stdout).splitlines()
            ]
            if len(names) != len(removed) or set(names) != removed:
                raise ValueError(f"unexpected preview: {names}")
            if preview is not None and names != preview:
                raise ValueError("preview order changed between runs")
            preview = names
        elif result.stdout or (
            mode == "malformed" and os.fsencode(malformed.name) not in result.stderr
        ):
            raise ValueError(f"unexpected output: {result.stdout!r}, {result.stderr!r}")
        if manifest(repo) != (after if mode == "apply" else before):
            raise ValueError(f"unexpected repository state after {mode}")
        shutil.rmtree(repo)
        return elapsed

    row = {}
    for cache in ("warm", "application-cold"):
        cold = cache != "warm"
        if not cold:
            for _ in range(2):
                run(invocation)
        row[cache] = timing([run(invocation, cold=cold) for _ in range(runs)])
        if strace:
            trace = output.with_name(f"{output.name}-{cache}.strace")
            run(
                (
                    strace,
                    "-f",
                    "-qq",
                    "-e",
                    "trace=clone,clone3,fork,vfork,%file,getdents,getdents64",
                    "-o",
                    trace,
                    *invocation,
                ),
                cold=cold,
            )
            counts = trace_counts(trace)
            # Each private wrapper execs /usr/bin/pacman in the same child.
            execs = counts["successful_execs"]["pacman"]
            if execs % 2:
                raise ValueError(f"unexpected pacman exec counts: {counts}")
            row[cache].update(
                pacman_launches=execs // 2,
                child_processes=counts["child_processes"],
                filesystem_calls=sum(counts["path_and_directory_syscalls"].values()),
                getdents64=counts["path_and_directory_syscalls"]["getdents64"],
            )
    if mode == "apply":
        profile = output.with_suffix(".prof")
        run(
            (
                work / ".venv/bin/python",
                "-IB",
                "-m",
                "cProfile",
                "-o",
                profile,
                ".mise/lib/repo/prune.py",
            ),
            profile=True,
        )
        for (_, _, func), (calls, _, self_time, total, _) in pstats.Stats(
            str(profile)
        ).stats.items():
            if func in ("current_entries", "remove_archives"):
                row[func] = {
                    "calls": calls,
                    "self_ms": round(self_time * 1000, 3),
                    "cumulative_ms": round(total * 1000, 3),
                }
    return row, preview


def benchmark(args, work, env, strace, output):
    repo = Path(env["REPO_DIR"])
    shutil.rmtree(repo)  # Only the Phase 0 fixture's archive directory.
    env["REPO_DB"] = str(repo / "bench.db")
    context = {"cwd": work, "env": env}
    plans = {}
    results = {}
    for count in (64, 256, 1024):
        template = work.parent / f"archives-{count}"
        removed = archives(template, count)
        for mode in ("preview", "apply", "malformed"):
            key = f"{count}-{mode}"
            print(key, flush=True)
            results[key], preview = benchmark_case(
                args.runs, template, context, removed, mode, strace, output / key
            )
            if preview is not None:
                plans[count] = preview
    return results, plans


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="new directory for benchmark artifacts"
    )
    parser.add_argument("--before", required=True, help="baseline Git revision")
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir()
    strace = shutil.which("strace")
    if (
        strace
        and subprocess.run(
            [strace, "-o", os.devnull, "/usr/bin/true"],
            capture_output=True,
            check=False,
        ).returncode
    ):
        print("strace unavailable: ptrace probe failed", flush=True)
        strace = None
    result = {
        "before_revision": capture("git", "rev-parse", args.before, cwd=ROOT).strip(),
        "versions": {
            tool: capture(tool, "--version").strip().splitlines()[0]
            for tool in ("mise", "/usr/bin/pacman", "paccache")
        },
        "strace": capture(strace, "--version").splitlines()[0] if strace else None,
        "after_source_sha256": {},
    }
    with tempfile.TemporaryDirectory(prefix="packages-prune-", dir="/tmp") as tmp:
        scratch = Path(tmp)
        for label in ("before", "after"):
            print(label, flush=True)
            stage = scratch / label
            stage.mkdir()
            work = stage / "checkout"
            subprocess.run(
                [
                    "git",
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
                    "-c",
                    "core.hooksPath=/dev/null",
                    "checkout",
                    "--quiet",
                    "--detach",
                    result["before_revision"],
                ],
                cwd=work,
                check=True,
            )
            if label == "after":
                for name in SOURCES:
                    relative = Path(".mise/lib/repo") / name
                    source = (ROOT / relative).read_bytes()
                    result["after_source_sha256"][name] = hashlib.sha256(
                        source
                    ).hexdigest()
                    (work / relative).write_bytes(source)
            shutil.copytree(ROOT / ".venv", work / ".venv", symlinks=True)
            output = args.output / label
            output.mkdir()
            result[label], plans = benchmark(
                args, work, fixture(work, stage), strace, output
            )
            if label == "before":
                before_plans = plans
            elif before_plans != plans:
                raise ValueError("batching changed preview order")
            (args.output / "prune.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
