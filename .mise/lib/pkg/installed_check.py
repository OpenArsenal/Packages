# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check upstream versions and format the read-only installed report."""

import glob
import json
import locale
import os
import re
import signal
import subprocess
import sys
import tempfile
import tomllib
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

MAX_WORKERS = 2
# Only overlap simple built-in sources with no process-wide config overrides.
PARALLEL_SOURCES = frozenset(
    (
        "archpkg",
        "github",
        "httpheader",
        "manual",
        "npm",
        "pypi",
        "regex",
        "rpmrepo",
        "snapcraft",
    )
)

FULL_HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE | re.ASCII)
DISPLAY_HASH = re.compile(r"[0-9a-f]{40,64}", re.IGNORECASE | re.ASCII)
COMMIT = re.compile(r"[0-9a-f]{7,64}", re.IGNORECASE | re.ASCII)
RELEASE = re.compile(r"[0-9]+(?:[._+][^\W_]+)*")
GROUPS = (
    ("outdated", "Outdated"),
    ("different-commit", "Different-commit"),
    ("newer", "Newer"),
    ("current", "Current"),
    ("skipped", "Skipped"),
    ("warning", "Warnings"),
)


@dataclass(frozen=True, slots=True)
class Row:
    status: str
    name: str
    detail: str


def json_strings(value: object) -> object:
    # jq rejects a lone leading surrogate and replaces a lone trailing one.
    # json.loads combines valid pairs, but preserves unpaired code points.
    if isinstance(value, str):
        if re.search(r"[\ud800-\udbff]", value):
            raise ValueError("unpaired leading surrogate")
        return re.sub(r"[\udc00-\udfff]", "\ufffd", value)
    if isinstance(value, dict):
        return {json_strings(key): json_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_strings(item) for item in value]
    return value


def objects(log: str) -> Iterator[dict[str, object]]:
    # jq consumed one JSON value per LF-delimited line. Other Unicode
    # line separators are legal inside JSON strings.
    for line in log.split("\n"):
        try:
            value = json.loads(line)
            if "\\u" in line:
                value = json_strings(value)
        except ValueError, RecursionError:
            continue
        if isinstance(value, dict):
            yield value


def redact(text: str, token: str) -> str:
    return text.replace(token, "[REDACTED]") if token else text


def compare(
    name: str, installed: str, latest: str, vercmp: Callable[[str, str], int]
) -> str:
    current = installed.split(":", 1)[-1].rsplit("-", 1)[0]
    if FULL_HASH.fullmatch(latest):
        match = re.search(r"(?:\.g|\+)([0-9a-fA-F]{7,64})$", current)
        commit = match[1] if match else current
        if COMMIT.fullmatch(commit):
            return (
                "current"
                if latest.lower().startswith(commit.lower())
                else "different-commit"
            )
        return "unknown"
    latest = latest.removeprefix("v")
    if name == "nccl-cuda12":
        latest = latest.rsplit("-", 1)[0]
    if (
        RELEASE.fullmatch(current)
        and RELEASE.fullmatch(latest)
        and not re.search(r"\.r[0-9]+", current)
    ):
        try:
            order = vercmp(current, latest)
        except OSError, ValueError, RuntimeError, TypeError:
            return "unknown"
        if type(order) is int:
            return {-1: "outdated", 0: "current", 1: "newer"}.get(order, "unknown")
    return "unknown"


def recipe_rows(
    log: str,
    result: int,
    base: str,
    installed: tuple[tuple[str, str], ...],
    token: str,
    vercmp: Callable[[str, str], int],
) -> tuple[tuple[Row, ...], int]:
    ignored_nulls = 0

    def shell_text(value: str) -> str:
        nonlocal ignored_nulls
        # The reference uses Bash command substitution for jq's raw output.
        ignored_nulls += int("\0" in value)
        return value.replace("\0", "").rstrip("\n")

    if result:
        if result in (124, 137):
            reason = "upstream timed out after 30s"
        elif re.search(r"rate.?limit", log, re.IGNORECASE):
            reason = (
                "GitHub rate limit reached; set GITHUB_TOKEN in .env or retry later"
            )
        else:
            errors = {
                item["event"]
                for item in objects(log)
                if item.get("level") == "error" and isinstance(item.get("event"), str)
            }
            reason = shell_text("; ".join(sorted(errors))) or (
                f"nvchecker exited {result}; check the package config or upstream"
            )
        return tuple(
            Row("warning", name, reason) for name, _ in installed
        ), ignored_nulls

    # Config checks and failure-only reports do not need an event index.
    from toolz import pipe
    from toolz.curried import groupby

    versions = tuple(
        item for item in objects(log) if item.get("event") in ("updated", "up-to-date")
    )
    # Only a string `name` can match jq's string arguments.
    by_name = pipe(
        (item for item in versions if isinstance(item.get("name"), str)),
        groupby(lambda item: item["name"]),
    )
    fallback = by_name.get(base, versions if len(versions) == 1 else ())
    rows = []
    for name, version in installed:
        matches = by_name.get(name, fallback)
        latest = matches[0].get("version") if matches else None
        latest = shell_text(latest) if isinstance(latest, str) else ""
        if not latest:
            rows.append(
                Row("warning", name, "no unambiguous upstream version returned")
            )
            continue

        status = compare(name, version, latest, vercmp)
        if token and token in latest:
            latest = redact(latest, token)
        elif DISPLAY_HASH.fullmatch(latest):
            latest = latest[:12]
        detail = f"{version} -> {latest}"
        rows.append(
            Row("warning", name, f"unsupported comparison ({detail})")
            if status == "unknown"
            else Row(status, name, detail)
        )
    return tuple(rows), ignored_nulls


def report(rows: Iterable[Row], strict: bool, token: str) -> tuple[str, int]:
    from toolz.curried import groupby, valmap

    groups = groupby(lambda row: row.status, rows)
    counts = valmap(len, groups)
    output = [f"Checked {sum(counts.values())} installed local package(s).\n"]
    for status, title in GROUPS:
        count = counts.get(status, 0)
        if status == "current":
            output.append(f"\n{title}: {count}\n")
        elif count:
            output.append(f"\n{title} ({count}):\n")
            output.extend(
                f"  {row.name}: {redact(row.detail, token)}\n" for row in groups[status]
            )
    return "".join(output), int(strict and bool(counts.keys() & {"skipped", "warning"}))


def stateless_config(source: Path, destination: Path) -> dict | None:
    original = source.read_bytes()
    filtered = re.sub(
        rb"(?m)^[ \t\v\f\r]*(?:oldver|newver)[ \t\v\f\r]*=[^\n]*(?:\n|$)", b"", original
    )
    expected = tomllib.loads(original.decode())
    options = expected.get("__config__", {})
    if not isinstance(options, dict):
        return None
    for key in ("oldver", "newver"):
        options.pop(key, None)
    if expected != tomllib.loads(filtered.decode()):
        return None
    destination.write_bytes(filtered)
    return expected


def can_overlap(config: dict) -> bool:
    if config.get("__config__"):
        return False
    entries = [entry for name, entry in config.items() if name != "__config__"]
    if len(entries) != 1 or not isinstance(entries[0], dict):
        return False
    entry = entries[0]
    source = entry.get("source")
    return (
        isinstance(source, str)
        and source in PARALLEL_SOURCES
        and "post_data" not in entry
        and entry.get("method", "HEAD") in ("GET", "HEAD")
    )


def fields(data: bytes, count: int):
    # Bash read -r splits horizontal IFS whitespace and gives the remainder
    # to the last field. It ignores an unterminated final .SRCINFO line.
    for line in data.replace(b"\0", b"").split(b"\n")[:-1]:
        values = re.split(rb"[ \t]+", line.strip(b" \t"), maxsplit=count - 1)
        yield [os.fsdecode(value) for value in values] + [""] * (count - len(values))


def run(source: Path, task: str) -> int:
    import pyalpm

    query = subprocess.run(["pacman", "-Q"], stdout=subprocess.PIPE, check=False)
    if query.returncode:
        return 1
    installed = {
        name: version for name, version in fields(query.stdout + b"\n", 2) if name
    }
    token = os.environ.get("GITHUB_TOKEN", "")
    tty = sys.stderr.isatty()
    clear = "\r\033[2K" if tty else ""
    rows = []
    pending = 0
    children = set()
    lock = Lock()
    stopping = False

    def interrupt(number, _frame):
        nonlocal pending
        pending = pending or number

    def check_interrupt():
        if pending:
            raise SystemExit(128 + pending)

    os.umask(0o077)
    locale.setlocale(locale.LC_COLLATE, "")
    with tempfile.TemporaryDirectory() as work:
        handlers = {
            number: signal.signal(number, interrupt)
            for number in (signal.SIGTERM, signal.SIGINT)
        }
        pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
        scheduled = deque()

        def check(directory, config):
            with tempfile.TemporaryFile(dir=work) as log:
                with lock:
                    if stopping or pending:
                        return None
                    child = subprocess.Popen(
                        [
                            "timeout",
                            "--kill-after=1s",
                            "30s",
                            "nvchecker",
                            "--logger",
                            "json",
                            "--failures",
                            "--tries",
                            "1",
                            *auth,
                            "-c",
                            config,
                        ],
                        cwd=directory,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        process_group=0,
                    )
                    children.add(child.pid)
                try:
                    status = child.wait()
                finally:
                    with lock:
                        children.remove(child.pid)
                log.seek(0)
                return status, log.read().decode("utf-8", "replace"), child.pid

        def collect(remaining=0):
            while len(scheduled) > remaining:
                check_interrupt()
                item = scheduled.popleft()
                if isinstance(item, Row):
                    rows.append(item)
                    continue
                future, base, packages = item
                if tty:
                    print(
                        f"{clear}Checking {packages[0][0]}…",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
                while not wait((future,), timeout=0.1).done:
                    check_interrupt()
                check_interrupt()
                status, log, pid = future.result()
                if status == -signal.SIGKILL:
                    print(
                        f'{task}: line 50: {pid:5d} Killed                     ( cd -- "$directory" && timeout --kill-after=1s 30s nvchecker --logger json --failures --tries 1 "${{auth[@]}}" -c "$work/config.toml" ) > "$work/log" 2>&1',
                        file=sys.stderr,
                    )
                print(clear, end="", file=sys.stderr, flush=True)
                result, ignored = recipe_rows(
                    log,
                    status if status >= 0 else 128 - status,
                    base,
                    packages,
                    token,
                    pyalpm.vercmp,
                )
                rows.extend(result)
                for _ in range(ignored):
                    print(
                        f"{task}: line 82: warning: command substitution: ignored null byte in input",
                        file=sys.stderr,
                    )

        try:
            auth = []
            if token:
                key = Path(work, "keys.toml")
                value = json.dumps(token, ensure_ascii=False).replace("\x7f", r"\u007f")
                key.write_text(f'[keys]\n"github.com" = {value}\n')
                auth = ["--keyfile", str(key)]
            names = sorted(
                glob.iglob("*/.SRCINFO", root_dir=source), key=locale.strxfrm
            )
            for index, name in enumerate(names):
                check_interrupt()
                collect(MAX_WORKERS * 2)
                metadata = source / name
                base = ""
                packages = []
                try:
                    content = metadata.read_bytes()
                except IsADirectoryError as error:
                    collect()
                    print(
                        f"{task}: line 53: read: 0: read error: {error.strerror}",
                        file=sys.stderr,
                    )
                    continue
                except OSError as error:
                    collect()
                    print(
                        f"{task}: line 50: {metadata}: {error.strerror}",
                        file=sys.stderr,
                    )
                    return 1
                for k, _, v in fields(content, 3):
                    if k == "pkgbase":
                        base = v
                    elif k == "pkgname" and not v:
                        collect()
                        print(
                            f"{task}: line 57: versions: bad array subscript",
                            file=sys.stderr,
                        )
                    elif k == "pkgname" and installed.get(v):
                        packages.append((v, installed[v]))
                if not packages:
                    continue
                directory = metadata.parent
                original = directory / ".nvchecker.toml"
                if not original.is_file():
                    original = directory / "nvchecker.toml"
                if not original.is_file():
                    scheduled.extend(
                        Row("skipped", p, "no nvchecker config") for p, _ in packages
                    )
                    continue
                config = Path(work, f"config-{index}.toml")
                try:
                    settings = stateless_config(original, config)
                except OSError, ValueError:
                    settings = None
                if settings is None:
                    scheduled.extend(
                        Row("warning", p, "unable to make nvchecker config read-only")
                        for p, _ in packages
                    )
                    continue
                overlap = can_overlap(settings)
                if not overlap:
                    collect()
                scheduled.append(
                    (pool.submit(check, directory, config), base, tuple(packages))
                )
                if not overlap:
                    collect()
            collect()
            check_interrupt()
            output, code = report(rows, os.environ.get("usage_strict") == "true", token)
            sys.stdout.buffer.write(os.fsencode(output))
            return code
        finally:
            # Block new launches before killing each active timeout and its group.
            with lock:
                stopping = True
                for pid in children:
                    with suppress(ProcessLookupError):
                        os.killpg(pid, signal.SIGKILL)
            pool.shutdown(cancel_futures=True)
            print(clear, end="", file=sys.stderr, flush=True)
            for number, handler in handlers.items():
                signal.signal(number, handler)
            check_interrupt()


if __name__ == "__main__":
    try:
        sys.exit(run(Path(sys.argv[1]), sys.argv[2]))
    except OSError as error:
        sys.exit(str(error))
