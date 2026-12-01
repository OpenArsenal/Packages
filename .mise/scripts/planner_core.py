# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Policy for the local build plan. No package manager or filesystem access."""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from itertools import chain
from pathlib import PurePath
from typing import NoReturn

from toolz import pipe
from toolz.curried import groupby, unique, valmap

type Comparator = Callable[[str, str], int]
type SortKey = Callable[[str], str]

SPEC = re.compile(r"^([^<>=]+)(<=|>=|=|<|>)(.+)$")
OUTPUT = re.compile(r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]*")


@dataclass(frozen=True)
class Requirement:
    raw: str
    name: str
    op: str = ""
    version: str = ""


@dataclass(frozen=True)
class Recipe:
    path: str
    pkgbase: str
    version: str | None
    outputs: tuple[str, ...]
    requires: tuple[Requirement, ...]
    provides: tuple[Requirement, ...]

    @property
    def label(self) -> str:
        return PurePath(self.path).name


@dataclass(frozen=True)
class Published:
    versions: tuple[tuple[str, str], ...] = ()
    aliases: tuple[tuple[Requirement, str], ...] = ()


class Failure(StrEnum):
    METADATA = "metadata"
    UNSATISFIED = "unsatisfied"
    CYCLE = "cycle"
    NATIVE = "native"
    COMPARISON = "comparison"


@dataclass(frozen=True)
class Diagnostic:
    kind: Failure
    message: str
    status: int = 1


@dataclass(frozen=True)
class NeedHost:
    """Request the external availability snapshot only if traversal needs it."""


class PlanError(Exception):
    def __init__(self, diagnostic: Diagnostic):
        self.diagnostic = diagnostic


def fail(kind: Failure, message: str, status: int = 1) -> NoReturn:
    raise PlanError(Diagnostic(kind, f"error: {message}", status))


def parse_spec(raw: str) -> Requirement:
    text = "".join(raw.split())
    match = SPEC.fullmatch(text)
    return Requirement(raw, *match.groups()) if match else Requirement(raw, text)


def parse_recipe(path: str, text: str, arch: str, sort_key: SortKey) -> Recipe:
    """Keep the recipe-wide union rather than interpreting per-output inheritance."""
    pairs = (
        (key, value)
        for line in text.split("\n")
        for key, sep, value in [line.lstrip().partition(" = ")]
        if sep
    )
    fields = pipe(
        pairs,
        groupby(lambda pair: pair[0]),
        valmap(lambda rows: tuple(v for _, v in rows)),
    )

    def first(key: str) -> str:
        return fields.get(key, ("",))[0]

    def ordered(keys: Iterable[str]) -> tuple[str, ...]:
        values = (
            value for key in keys for value in fields.get(key, ()) if value.strip()
        )
        return pipe(
            values, lambda rows: sorted(rows, key=sort_key), unique(key=sort_key), tuple
        )

    epoch, pkgver, pkgrel = (first(key) for key in ("epoch", "pkgver", "pkgrel"))
    version = f"{pkgver}-{pkgrel}" if pkgver and pkgrel else None
    if version and epoch and epoch != "0":
        version = f"{epoch}:{version}"

    def specs(*keys: str) -> tuple[Requirement, ...]:
        return tuple(
            map(
                parse_spec,
                ordered(key for base in keys for key in (base, f"{base}_{arch}")),
            )
        )

    return Recipe(
        path,
        first("pkgbase"),
        version,
        ordered(("pkgname",)),
        specs("depends", "makedepends", "checkdepends"),
        specs("provides"),
    )


def candidate_index(recipes: tuple[Recipe, ...]) -> dict[str, tuple[Recipe, ...]]:
    # Register in three passes so a directory always wins over an earlier alias.
    entries = chain(
        ((recipe.label, recipe) for recipe in recipes),
        (
            (name, recipe)
            for recipe in recipes
            for name in (recipe.pkgbase, *recipe.outputs)
            if name
        ),
        (
            (req.name, recipe)
            for recipe in recipes
            for req in recipe.provides
            if req.name
        ),
    )
    return pipe(
        entries,
        groupby(lambda entry: entry[0]),
        valmap(
            lambda rows: tuple(
                unique((recipe for _, recipe in rows), key=lambda recipe: recipe.path)
            )
        ),
    )


def compare(left: str, right: str, comparator: Comparator) -> int:
    try:
        result = comparator(left, right)
    except OSError, ValueError, RuntimeError, TypeError:
        fail(
            Failure.COMPARISON,
            f"unable to compare package versions: {left} and {right}",
            2,
        )
    if type(result) is not int or result not in (-1, 0, 1):
        fail(Failure.COMPARISON, f"invalid vercmp result for {left} and {right}", 2)
    return result


def satisfies(actual: str, req: Requirement, comparator: Comparator) -> bool:
    if not req.op or not req.version:
        return True
    cmp = compare(actual, req.version, comparator)
    return {"=": cmp == 0, ">": cmp > 0, "<": cmp < 0, ">=": cmp >= 0, "<=": cmp <= 0}[
        req.op
    ]


def stable_order(
    paths: tuple[str, ...], prerequisites: Mapping[str, set[str]]
) -> tuple[str, ...]:
    ordered: list[str] = []
    placed: set[str] = set()
    while len(ordered) < len(paths):
        previous = len(ordered)
        for path in paths:
            if path not in placed and prerequisites.get(path, set()) <= placed:
                ordered.append(path)
                placed.add(path)
        if len(ordered) == previous:
            fail(Failure.CYCLE, "dependency cycle among planned package replacements")
    return tuple(ordered)


def plan(
    candidates: Mapping[str, tuple[Recipe, ...]],
    selected: tuple[Recipe, ...],
    published: Published,
    comparator: Comparator,
    *,
    force: bool = False,
    host: Mapping[str, bool | Diagnostic] | None = None,
) -> tuple[str, ...] | Diagnostic | NeedHost:
    """Plan in Bash's discovery order, then reconcile replacement edges."""
    forced = {recipe.path for recipe in selected} if force else set()
    states: dict[str, str] = {}
    postorder: list[Recipe] = []
    edges: dict[str, set[str]] = {}
    versions: dict[str, str] = {}
    aliases = groupby(lambda pair: pair[0].name, published.aliases)

    def version(recipe: Recipe, message: str, status: int = 1) -> str:
        if recipe.version is None:
            fail(Failure.METADATA, message, status)
        return recipe.version

    def match(actual: str, req: Requirement) -> bool:
        return satisfies(actual, req, comparator)

    def edge(consumer: str, provider: str) -> None:
        if provider != consumer:
            edges.setdefault(consumer, set()).add(provider)

    def provider_matches(recipe: Recipe, req: Requirement) -> bool:
        if not req.version:
            return True  # Registration already makes this an unversioned candidate.
        if req.name in recipe.outputs and match(
            version(recipe, f"unable to inspect local providers for: {req.raw}"), req
        ):
            return True
        return any(
            p.name == req.name and p.op == "=" and p.version and match(p.version, req)
            for p in recipe.provides
        )

    def published_matches(req: Requirement) -> bool:
        return (req.name in versions and match(versions[req.name], req)) or any(
            (not req.version or (provide.version and match(provide.version, req)))
            for provide, _ in aliases.get(req.name, ())
        )

    def visit(recipe: Recipe) -> None:
        path = recipe.path
        state = states.get(path)
        if state == "done" or (state == "satisfied" and path not in forced):
            return
        if state == "visiting":
            fail(Failure.CYCLE, f"dependency cycle detected at package: {recipe.label}")
        states[path] = "visiting"
        if not recipe.outputs or any(
            not OUTPUT.fullmatch(output) for output in recipe.outputs
        ):
            fail(
                Failure.METADATA,
                f"package declares no valid outputs: {path}",
                2 if path not in forced else 1,
            )

        if path not in forced:
            wanted = version(
                recipe, f"unable to determine package version for: {path}", 2
            )
            if all(
                output in versions
                and match(versions[output], Requirement(output, output, ">=", wanted))
                for output in recipe.outputs
            ):
                states[path] = "satisfied"
                return

        try:
            for req in recipe.requires:
                if not req.name:
                    continue
                if req.name in recipe.outputs:
                    if req.version:
                        own = version(
                            recipe,
                            f"unable to inspect split-package version for: {path}",
                        )
                        if not match(own, req):
                            fail(
                                Failure.UNSATISFIED,
                                f"split-package output '{req.name}' ({own}) is incompatible with dependency '{req.raw}' in {recipe.label}",
                            )
                    continue

                choices = candidates.get(req.name, ())
                for candidate in choices:
                    if (
                        req.version
                        and candidate.path in forced
                        and req.name in candidate.outputs
                    ):
                        actual = version(
                            candidate,
                            f"unable to inspect forced replacement version for: {req.name}",
                        )
                        if not match(actual, req):
                            fail(
                                Failure.UNSATISFIED,
                                f"forced replacement of '{req.name}' by {candidate.label} ({actual}) is incompatible with dependency '{req.name}{req.op}{req.version}'",
                            )

                provider = next(
                    (
                        item
                        for item in choices
                        if item.path in forced and provider_matches(item, req)
                    ),
                    None,
                )
                if provider is None:
                    if published_matches(req):
                        continue
                    if host is None:
                        raise HostRequired
                    available = host.get(req.raw)
                    if isinstance(available, Diagnostic):
                        raise PlanError(available)
                    if available is None:
                        fail(
                            Failure.NATIVE,
                            f"missing native availability result for: {req.raw}",
                        )
                    if available:
                        continue
                    provider = next(
                        (item for item in choices if provider_matches(item, req)), None
                    )
                    if provider is None:
                        fail(
                            Failure.UNSATISFIED,
                            f"unresolved dependency for {path}: {req.raw}",
                        )
                    if provider.path != path:
                        forced.add(provider.path)
                if provider.path != path:
                    visit(provider)
                    edge(path, provider.path)
        except PlanError as exc:
            diagnostic = exc.diagnostic
            raise PlanError(Diagnostic(diagnostic.kind, diagnostic.message)) from exc
        postorder.append(recipe)
        states[path] = "done"

    def reconcile() -> tuple[str, ...]:
        outputs: dict[str, tuple[Recipe, str]] = {}
        for recipe in postorder:
            actual = version(
                recipe, f"unable to read planned package version: {recipe.path}"
            )
            for output in recipe.outputs:
                if output in outputs:
                    fail(
                        Failure.METADATA,
                        f"multiple planned recipes would publish '{output}'",
                    )
                outputs[output] = recipe, actual

        for recipe in postorder:
            for req in recipe.requires:
                if req.name in outputs:
                    provider, actual = outputs[req.name]
                    if provider.path == recipe.path:
                        continue
                    if not match(actual, req):
                        fail(
                            Failure.UNSATISFIED,
                            f"planned replacement of '{req.name}' by {provider.label} ({actual}) is incompatible with dependency '{req.raw}' of {recipe.label}",
                        )
                    edge(recipe.path, provider.path)
                    continue
                owners = {
                    owner
                    for provide, owner in aliases.get(req.name, ())
                    if not req.version
                    or (provide.version and match(provide.version, req))
                }
                if not owners or owners - outputs.keys():
                    continue
                if req.name in versions and match(versions[req.name], req):
                    continue
                for candidate in postorder:
                    if any(
                        p.name == req.name
                        and (
                            not req.version
                            or (p.op == "=" and p.version and match(p.version, req))
                        )
                        for p in candidate.provides
                    ):
                        edge(recipe.path, candidate.path)
                        break
                else:
                    fail(
                        Failure.UNSATISFIED,
                        f"planned replacement removes the published provider for '{req.raw}' required by {recipe.label}",
                    )
        return stable_order(tuple(recipe.path for recipe in postorder), edges)

    try:
        for name, actual in published.versions:
            if name not in versions or compare(actual, versions[name], comparator) > 0:
                versions[name] = actual
        for recipe in selected:
            visit(recipe)
        return reconcile()
    except HostRequired:
        return NeedHost()
    except PlanError as exc:
        return exc.diagnostic


class HostRequired(Exception):
    pass
