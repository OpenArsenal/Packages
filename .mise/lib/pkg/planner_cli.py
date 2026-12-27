# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Imperative boundary for the build planner. Native handles never enter the core."""

import locale
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from tempfile import TemporaryDirectory

import pyalpm

# -I excludes the script directory. Add only the trusted toolkit directory.
LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_trust import command, copy_trust
from planner_core import (
    Diagnostic,
    Failure,
    NeedHost,
    Published,
    Recipe,
    candidate_index,
    parse_recipe,
    parse_spec,
    plan,
)

sys.path.insert(0, str(LIB / "repo"))
from records import read_packages

REPO_NAME = re.compile(r"[a-zA-Z0-9_@.+-]+")
# pacman's --ask inverts the default affirmative answer for this libalpm question.
DECLINE_KEY_IMPORT = str(1 << 6)


def read_records(database: Path) -> Published:
    packages = read_packages(database)
    return Published(
        tuple((pkg.name, pkg.version) for pkg in packages),
        tuple((parse_spec(raw), pkg.name) for pkg in packages for raw in pkg.provides),
    )


def read_recipe(path: str, arch: str) -> Recipe:
    directory = Path(path)
    srcinfo = directory / ".SRCINFO"
    text = (
        srcinfo.read_bytes().decode("utf-8", "surrogateescape")
        if srcinfo.is_file()
        else command(["makepkg", "--printsrcinfo"], cwd=directory)
    )
    return parse_recipe(path, text, arch, locale.strxfrm)


def select(
    entries: list[str], packages: str, index: dict[str, tuple[Recipe, ...]], arch: str
) -> tuple[Recipe, ...] | Diagnostic:
    chosen = []
    for entry in entries:
        if os.path.isdir(entry):
            path = Path(entry)
        elif "/" not in entry and os.path.isdir(os.path.join(packages, entry)):
            path = Path(packages, entry)
        else:
            if entry not in index:
                return Diagnostic(
                    Failure.METADATA, f"error: no local package provides: {entry}"
                )
            chosen.append(index[entry][0])
            continue
        path = path.resolve(strict=True)
        if not (path / "PKGBUILD").is_file():
            return Diagnostic(
                Failure.METADATA, f"error: PKGBUILD not found: {path / 'PKGBUILD'}"
            )
        recipe = read_recipe(str(path), arch)
        chosen.append(recipe)
    return tuple(chosen)


def verify_signatures(
    conf: list[str], scratch: Path, signed: dict[str, list[str]]
) -> None:
    if not signed:
        return
    original = Path(command([*conf, "GPGDir"]).strip())
    if not original.is_absolute():
        raise ValueError("invalid effective GPGDir")
    # pyalpm exposes an empty pkgcache for both empty and invalid databases.
    # --list validates cached signatures and exits before transaction setup.
    # No mirrors, key-fetch configuration, or secret key files are copied.
    config = scratch / "signed.conf"
    config.write_text(
        "[options]\n"
        + "".join(
            f"[{name}]\nSigLevel = {' '.join(level)}\n"
            for name, level in signed.items()
        )
    )
    # Without a per-user runtime directory GnuPG binds S.keyboxd in its home.
    # Keep that Unix socket path short even when TMPDIR is deeply nested.
    with TemporaryDirectory(prefix="pkg-gpg-", dir="/tmp") as keyring:
        copy_trust(original, Path(keyring))
        gpgconf = ["gpgconf", "--homedir", keyring]
        socketdir = Path(command([*gpgconf, "--list-dirs", "socketdir"]).strip())
        try:
            command(
                [
                    "pacman",
                    "--config",
                    str(config),
                    "--root",
                    str(scratch),
                    "--dbpath",
                    str(scratch),
                    "--gpgdir",
                    keyring,
                    "--logfile",
                    str(scratch / "log"),
                    "--ask",
                    DECLINE_KEY_IMPORT,
                    "--sync",
                    "--list",
                ],
                timeout=30,
            )
        finally:
            command([*gpgconf, "--kill", "all"], timeout=10)
            if (
                socketdir.is_absolute()
                and socketdir != Path(keyring)
                and socketdir.is_dir()
            ):
                command([*gpgconf, "--remove-socketdir"], timeout=10)


def native_availability(
    targets: Iterable[str], *, config: Path | None = None
) -> dict[str, bool | Diagnostic]:
    """Read a private copy so libalpm never opens the live database or keyring."""
    targets = tuple(dict.fromkeys(targets))
    conf = ["pacman-conf", *(["--config", str(config)] if config is not None else [])]
    try:
        root, dbpath, architectures = (
            command([*conf, key]).split()
            if key == "Architecture"
            else command([*conf, key]).strip()
            for key in ("RootDir", "DBPath", "Architecture")
        )
        names = command([*conf, "--repo-list"]).splitlines()
        default_siglevel = command([*conf, "SigLevel"]).split()
        if (
            not Path(root).is_absolute()
            or not Path(dbpath).is_absolute()
            or any(
                not REPO_NAME.fullmatch(name) or name in (".", "..") for name in names
            )
        ):
            return native_error(targets, "invalid effective pacman configuration")

        with TemporaryDirectory(prefix="packaging-planner-") as scratch:
            path = Path(scratch)
            (path / "sync").mkdir()
            local = Path(dbpath) / "local"
            if local.is_dir():
                shutil.copytree(local, path / "local")
            handle = pyalpm.Handle(root, scratch)
            dbs = {}
            eligible = []
            signed = {}
            for name in names:
                usage = command([*conf, "--repo", name, "Usage"]).split()
                siglevel = (
                    command([*conf, "--repo", name, "SigLevel"]).split()
                    or default_siglevel
                )
                if not usage or set(usage) & {"All", "Install", "Upgrade"}:
                    eligible.append(name)

                origin = Path(dbpath) / "sync" / f"{name}.db"
                copied = path / "sync" / origin.name
                if not origin.is_file():
                    return native_error(
                        targets, f"missing host repository database: {origin}"
                    )
                shutil.copyfile(origin, copied)
                signature = origin.with_suffix(".db.sig")
                has_signature = os.path.lexists(signature)
                if "DatabaseNever" not in siglevel and (
                    "DatabaseRequired" in siglevel or has_signature
                ):
                    if has_signature:
                        if not signature.is_file():
                            return native_error(
                                targets, f"unreadable database signature: {signature}"
                            )
                        shutil.copyfile(signature, copied.with_suffix(".db.sig"))
                    signed[name] = [
                        "DatabaseRequired" if token == "DatabaseOptional" else token
                        for token in siglevel
                    ]

            verify_signatures(conf, path, signed)
            for name in names:
                copied = path / "sync" / f"{name}.db"
                records = read_records(copied)
                db = handle.register_syncdb(name, 0)
                packages = Counter(
                    (package.name, package.version) for package in db.pkgcache
                )
                if packages != Counter(records.versions):
                    return native_error(
                        targets, f"incomplete native metadata for repository: {name}"
                    )
                dbs[name] = db

            def accepted(package) -> bool:
                return not architectures or package.arch in (
                    None,
                    "",
                    "any",
                    *architectures,
                )

            result = {}
            for target in targets:
                if "/" in target:
                    repository, request = target.split("/", 1)
                    if repository not in dbs:
                        result[target] = False
                        continue
                    search = (dbs[repository],)
                    groups = search
                else:
                    request = target
                    search = tuple(dbs[name] for name in eligible)
                    groups = tuple(dbs.values())
                package = (
                    handle.find_dbs_satisfier(list(search), request) if search else None
                )
                if package is not None:
                    result[target] = accepted(package)
                else:
                    # Pacman's target resolution can fall back to a same-named group.
                    members = pyalpm.find_grp_pkgs(list(groups), request)
                    result[target] = bool(members) and all(map(accepted, members))
            return result
    except (subprocess.SubprocessError, OSError, ValueError, pyalpm.error) as error:
        message = (
            str(error)
            if not isinstance(error, subprocess.SubprocessError)
            else "a pacman configuration, signature check, or archive read failed"
        )
        return native_error(targets, message)


def native_error(targets: Iterable[str], message: str) -> dict[str, bool | Diagnostic]:
    diagnostic = Diagnostic(
        Failure.NATIVE, f"error: unable to inspect host package availability: {message}"
    )
    return dict.fromkeys(targets, diagnostic)


def completed_plan(
    force: str, entries: list[str], refresh: Callable[[Path], bool] | None = None
) -> tuple[str, ...] | Diagnostic:
    if force not in ("true", "false"):
        return Diagnostic(Failure.METADATA, f"error: invalid force flag: {force}", 2)

    published = Published()
    database = os.environ.get("REPO_DB")
    if database:
        try:
            published = read_records(Path(database))
        except OSError, subprocess.CalledProcessError, ValueError:
            return Diagnostic(
                Failure.NATIVE,
                f"error: unable to inspect repository database: {database}",
            )

    packages = os.environ["PACKAGES_DIR"]
    arch = os.environ.get("CARCH") or os.uname().machine
    locale.setlocale(locale.LC_COLLATE, "")
    try:
        with os.scandir(packages) as recipes:
            catalog = tuple(
                read_recipe(entry.path, arch)
                for entry in sorted(
                    recipes, key=lambda entry: locale.strxfrm(entry.name)
                )
                if not entry.name.startswith(".")
                and (Path(entry.path) / "PKGBUILD").is_file()
            )
        index = candidate_index(catalog)
        selected = select(entries, packages, index, arch)
    except (OSError, subprocess.CalledProcessError) as error:
        return Diagnostic(
            Failure.METADATA, f"error: unable to read recipe metadata: {error}"
        )
    if isinstance(selected, Diagnostic):
        return selected
    if refresh is not None:
        directories = dict.fromkeys(Path(recipe.path).resolve() for recipe in selected)
        changed = {path for path in directories if refresh(path)}
        if changed:
            catalog = tuple(
                read_recipe(recipe.path, arch)
                if Path(recipe.path).resolve() in changed
                else recipe
                for recipe in catalog
            )
            index = candidate_index(catalog)
            # A removed output or alias must not silently switch providers.
            refreshed = select(entries, packages, index, arch)
            if isinstance(refreshed, Diagnostic):
                return refreshed
            for entry, old, new in zip(entries, selected, refreshed, strict=True):
                if old.path != new.path:
                    return Diagnostic(
                        Failure.METADATA,
                        f"error: provider changed during refresh: {entry}",
                    )
            selected = refreshed
    result = plan(index, selected, published, pyalpm.vercmp, force=force == "true")
    if isinstance(result, NeedHost):
        targets = (
            req.raw
            for recipe in (*catalog, *selected)
            for req in recipe.requires
            if req.name
        )
        host = native_availability(targets)
        result = plan(
            index, selected, published, pyalpm.vercmp, force=force == "true", host=host
        )
    if isinstance(result, NeedHost):
        return Diagnostic(Failure.NATIVE, "error: missing native planner snapshot")
    return result


def preview(paths):
    for path in paths:
        sys.stdout.buffer.write(os.fsencode(f"{os.path.basename(path)}\t{path}\n"))
    return 0
