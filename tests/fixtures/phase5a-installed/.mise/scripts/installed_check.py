# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 4 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interpret one nvchecker run and format the read-only installed report."""

import json
import os
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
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


def main(mode: str, *args: str) -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    if mode == "keyfile":
        value = json.dumps(token, ensure_ascii=False).replace("\x7f", r"\u007f")
        print(f'[keys]\n"github.com" = {value}')
    elif mode == "stateless":
        try:
            return int(not stateless_config(Path(args[0]), Path(args[1])))
        except OSError, ValueError:
            return 1
    elif mode == "recipe":
        import pyalpm

        task, line, path, result, base, *packages = args
        log = Path(path).read_bytes().decode("utf-8", "replace")
        rows, ignored_nulls = recipe_rows(
            log,
            int(result),
            base,
            tuple(batched(packages, 2, strict=True)),
            token,
            pyalpm.vercmp,
        )
        for _ in range(ignored_nulls):
            print(
                f"{task}: line {line}: warning: command substitution: ignored null byte in input",
                file=sys.stderr,
            )
        for row in rows:
            print(row.status, row.name, row.detail, sep="\0", end="\0")
    elif mode == "report":
        path, strict = args
        fields = Path(path).read_bytes().decode("utf-8", "surrogateescape").split("\0")
        if fields.pop() != "":
            raise ValueError("incomplete report rows")
        output, status = report(
            (Row(*record) for record in batched(fields, 3, strict=True)),
            strict == "true",
            token,
        )
        sys.stdout.buffer.write(output.encode("utf-8", "surrogateescape"))
        return status
    else:
        raise ValueError("unknown installed checker mode")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
