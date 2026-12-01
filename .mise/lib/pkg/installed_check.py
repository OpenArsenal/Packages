# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interpret one nvchecker run and format the read-only installed report."""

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
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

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


def stateless_config(source: Path, destination: Path) -> bool:
    original = source.read_bytes()
    filtered = re.sub(
        rb"(?m)^[ \t\v\f\r]*(?:oldver|newver)[ \t\v\f\r]*=[^\n]*(?:\n|$)", b"", original
    )
    expected = tomllib.loads(original.decode())
    options = expected.get("__config__", {})
    if not isinstance(options, dict):
        return False
    for key in ("oldver", "newver"):
        options.pop(key, None)
    if expected != tomllib.loads(filtered.decode()):
        return False
    destination.write_bytes(filtered)
    return True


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
    active = False
    pending = 0

    def interrupt(number, _frame):
        nonlocal pending
        if active:
            pending = number
        else:
            raise SystemExit(128 + number)

    os.umask(0o077)
    locale.setlocale(locale.LC_COLLATE, "")
    with tempfile.TemporaryDirectory() as work:
        signal.signal(signal.SIGTERM, interrupt)
        signal.signal(signal.SIGINT, interrupt)
        try:
            auth = []
            if token:
                key = Path(work, "keys.toml")
                value = json.dumps(token, ensure_ascii=False).replace("\x7f", r"\u007f")
                key.write_text(f'[keys]\n"github.com" = {value}\n')
                auth = ["--keyfile", str(key)]
            config = Path(work, "config.toml")
            for name in sorted(
                glob.iglob("*/.SRCINFO", root_dir=source), key=locale.strxfrm
            ):
                metadata = source / name
                base = ""
                packages = []
                try:
                    content = metadata.read_bytes()
                except IsADirectoryError as error:
                    print(
                        f"{task}: line 53: read: 0: read error: {error.strerror}",
                        file=sys.stderr,
                    )
                    continue
                except OSError as error:
                    print(
                        f"{task}: line 50: {metadata}: {error.strerror}",
                        file=sys.stderr,
                    )
                    return 1
                for k, _, v in fields(content, 3):
                    if k == "pkgbase":
                        base = v
                    elif k == "pkgname" and not v:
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
                    rows.extend(
                        Row("skipped", p, "no nvchecker config") for p, _ in packages
                    )
                    continue
                try:
                    valid = stateless_config(original, config)
                except OSError, ValueError:
                    valid = False
                if not valid:
                    rows.extend(
                        Row("warning", p, "unable to make nvchecker config read-only")
                        for p, _ in packages
                    )
                    continue
                if tty:
                    print(
                        f"{clear}Checking {packages[0][0]}…",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
                active = True
                try:
                    with tempfile.TemporaryFile(dir=work) as log:
                        with subprocess.Popen(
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
                        ) as child:
                            status = child.wait()
                        log.seek(0)
                        text = log.read().decode("utf-8", "replace")
                finally:
                    active = False
                if pending:
                    raise SystemExit(128 + pending)
                if status == -signal.SIGKILL:
                    print(
                        f'{task}: line 50: {child.pid:5d} Killed                     ( cd -- "$directory" && timeout --kill-after=1s 30s nvchecker --logger json --failures --tries 1 "${{auth[@]}}" -c "$work/config.toml" ) > "$work/log" 2>&1',
                        file=sys.stderr,
                    )
                print(clear, end="", file=sys.stderr, flush=True)
                result, ignored = recipe_rows(
                    text,
                    status if status >= 0 else 128 - status,
                    base,
                    tuple(packages),
                    token,
                    pyalpm.vercmp,
                )
                rows.extend(result)
                for _ in range(ignored):
                    print(
                        f"{task}: line 82: warning: command substitution: ignored null byte in input",
                        file=sys.stderr,
                    )
            output, code = report(rows, os.environ.get("usage_strict") == "true", token)
            sys.stdout.buffer.write(os.fsencode(output))
            return code
        finally:
            print(clear, end="", file=sys.stderr, flush=True)


if __name__ == "__main__":
    try:
        sys.exit(run(Path(sys.argv[1]), sys.argv[2]))
    except OSError as error:
        sys.exit(str(error))
