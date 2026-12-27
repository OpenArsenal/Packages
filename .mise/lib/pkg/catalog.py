# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recipe metadata and ordered catalog shared by planning and maintenance."""

import locale
import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath

import pyalpm
from toolz import unique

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


def version_order(left: str, right: str) -> int:
    try:
        result = pyalpm.vercmp(left, right)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        raise ValueError(
            f"unable to compare package versions: {left} and {right}"
        ) from exc
    if type(result) is not int or result not in (-1, 0, 1):
        raise ValueError(f"invalid vercmp result for {left} and {right}")
    return result


def parse_spec(raw: str) -> Requirement:
    text = "".join(raw.split())
    match = SPEC.fullmatch(text)
    return Requirement(raw, *match.groups()) if match else Requirement(raw, text)


def parse_recipe(path: str, text: str, arch: str) -> Recipe:
    """Collect dependencies across all outputs of a recipe."""
    fields = defaultdict(list)
    for line in text.split("\n"):
        key, separator, value = line.lstrip().partition(" = ")
        if separator:
            fields[key].append(value)

    def first(key: str) -> str:
        return fields.get(key, ("",))[0]

    def ordered(keys: Iterable[str]) -> tuple[str, ...]:
        values = (
            value for key in keys for value in fields.get(key, ()) if value.strip()
        )
        return tuple(unique(sorted(values, key=locale.strxfrm), key=locale.strxfrm))

    epoch, pkgver, pkgrel = (first(key) for key in ("epoch", "pkgver", "pkgrel"))
    version = f"{pkgver}-{pkgrel}" if pkgver and pkgrel else None
    if version and epoch and epoch != "0":
        version = f"{epoch}:{version}"

    def specs(*keys: str) -> tuple[Requirement, ...]:
        variants = (key for base in keys for key in (base, f"{base}_{arch}"))
        return tuple(map(parse_spec, ordered(variants)))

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
    return parse_recipe(str(path), os.fsdecode(data), arch)


def read_catalog(root: Path, arch: str) -> tuple[Recipe, ...]:
    return tuple(
        recipe_facts(path, arch)
        for path in sorted(root.iterdir(), key=lambda p: locale.strxfrm(p.name))
        if not path.name.startswith(".") and (path / "PKGBUILD").is_file()
    )


def candidate_index(recipes: tuple[Recipe, ...]) -> dict[str, tuple[Recipe, ...]]:
    # Register in three passes so a directory always wins over an earlier alias.
    index = defaultdict(dict)
    for recipe in recipes:
        index[recipe.label].setdefault(recipe.path, recipe)
    for recipe in recipes:
        for name in (recipe.pkgbase, *recipe.outputs):
            if name:
                index[name].setdefault(recipe.path, recipe)
    for recipe in recipes:
        for alias in recipe.provides:
            if alias.name:
                index[alias.name].setdefault(recipe.path, recipe)
    return {name: tuple(paths.values()) for name, paths in index.items()}
