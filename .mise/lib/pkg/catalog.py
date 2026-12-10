# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recipe metadata and ordered catalog shared by planning and maintenance."""

import locale
import os
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import chain
from pathlib import Path, PurePath

from toolz import pipe
from toolz.curried import groupby, unique, valmap

type SortKey = Callable[[str], str]

SPEC = re.compile(r"^([^<>=]+)(<=|>=|=|<|>)(.+)$")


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


def recipe_facts(path: Path, arch: str) -> Recipe:
    info = path / ".SRCINFO"
    data = (
        info.read_bytes()
        if info.is_file()
        else subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=path)
    )
    return parse_recipe(str(path), os.fsdecode(data), arch, locale.strxfrm)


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
