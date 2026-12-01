# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Imperative boundary for the build planner. Native handles never enter the core."""

import locale
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory

import pyalpm

# -I excludes the script directory. Add only the trusted toolkit directory.
LIB = Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(Path(__file__).resolve().parent))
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

REPO_NAME = re.compile(r"[a-zA-Z0-9_@.+-]+")
# pacman's --ask inverts the default affirmative answer for this libalpm question.
DECLINE_KEY_IMPORT = str(1 << 6)
SQLITE_WRITES = "write-file,make-reg,remove-file,truncate"
TRUST_MODELS = {"auto", "pgp", "classic", "direct", "always"}
# Only options that do not relocate trust data, execute helpers, or change the
# backend can go into the relocated home. Never silently drop a trust option.
HOME_CONFIG = {
    "common.conf": {"use-keyboxd"},
    "gpg.conf": {
        "no-greeting",
        "no-permission-warning",
        "keyserver",
        "keyserver-options",
        "trust-model",
        "trusted-key",
        "completes-needed",
        "marginals-needed",
        "max-cert-depth",
        "min-cert-level",
        "weak-digest",
        "disable-pubkey-algo",
        "no-auto-key-import",
        "no-auto-key-retrieve",
    },
    "keyboxd.conf": {"quiet", "verbose"},
}
PUBLIC_RINGS = ("pubring.gpg", "pubring.kbx")
PUBLIC_TRUST = (*PUBLIC_RINGS, "trustdb.gpg", *HOME_CONFIG)


def command(
    args: list[str], *, cwd: Path | None = None, timeout: int | None = None
) -> str:
    return subprocess.run(
        args,
        cwd=cwd,
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
        timeout=timeout,
    ).stdout


def read_records(database: Path) -> Published:
    # Keep the checked read and completeness rules also used by the Bash planner.
    output = command(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1/repo/inspect.sh"; repo::db_records "$2"',
            "bash",
            str(LIB),
            str(database),
        ]
    )
    rows = [
        line.split("\t") for line in output.split("\n") if line[:2] in ("P\t", "R\t")
    ]
    return Published(
        tuple((name, version) for kind, name, version in rows if kind == "P"),
        tuple((parse_spec(raw), owner) for kind, raw, owner in rows if kind == "R"),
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


def trust_stamp(source: Path) -> tuple[int, ...] | None:
    try:
        info = source.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"not an independent regular trust file: {source}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_dormant_tofu(keyring: Path, model: str) -> None:
    # The copied home configuration was checked, but GnuPG also loads system
    # options. Do not infer precedence or relocate system configuration.
    system = Path(command(["gpgconf", "--list-dirs", "sysconfdir"]).strip())
    if (
        not system.is_absolute()
        or (system.exists() and not os.access(system, os.R_OK | os.X_OK))
        or os.path.lexists(system / "gpg.conf")
        or any(system.glob("gpg.conf-*"))
    ):
        raise ValueError(
            "cannot prove TOFU is inactive with system GnuPG configuration"
        )
    if model != "auto":
        return  # Explicit non-TOFU model in the checked configuration.

    # Ask GnuPG for the documented 'tru' record of this exact private copy.
    # The probe has no keyring or configuration and must not warm the trustdb.
    probe = keyring / "trust-model-probe"
    probe.mkdir(mode=0o700)
    trustdb = keyring / "trustdb.gpg"
    before = trust_stamp(trustdb)
    output = command(
        [
            "gpg",
            "--no-options",
            "--no-keyring",
            "--homedir",
            str(probe),
            "--trustdb-name",
            str(trustdb),
            "--batch",
            "--no-auto-check-trustdb",
            "--with-colons",
            "--list-keys",
        ],
        timeout=15,
    )
    records = [
        line.split(":") for line in output.splitlines() if line.startswith("tru:")
    ]
    if (
        len(records) != 1
        or len(records[0]) < 3
        or "t" in records[0][1]
        or records[0][2] not in {"0", "1"}
        or trust_stamp(trustdb) != before
    ):
        raise ValueError(
            "cannot prove TOFU is inactive with the stored GnuPG trust model"
        )


def copy_trust(original: Path, keyring: Path) -> None:
    sources = {name: original / name for name in PUBLIC_TRUST}
    if any(original.glob("gpg.conf-*")):
        raise ValueError("unsupported versioned GnuPG configuration")
    before = {name: trust_stamp(source) for name, source in sources.items()}
    for name, identity in before.items():
        if identity is None:
            continue
        source = sources[name]
        # Don't follow a symlink substituted between the stat and copy.
        with os.fdopen(
            os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as reader:
            info = os.fstat(reader.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != identity[:2]
            ):
                raise ValueError(f"trust file changed during snapshot: {source}")
            (keyring / source.name).write_bytes(reader.read())

    models = set()
    for name, allowed in HOME_CONFIG.items():
        configuration = keyring / name
        if not configuration.exists():
            continue
        for line in configuration.read_text().splitlines():
            fields = line.split(maxsplit=1)
            if not fields or fields[0].startswith("#"):
                continue
            option = fields[0]
            value = fields[1].strip() if len(fields) == 2 else ""
            if option not in allowed or (
                option == "trust-model" and value.strip() not in TRUST_MODELS
            ):
                if option == "trust-model" and value in {"tofu", "tofu+pgp"}:
                    raise ValueError(f"unsupported active GnuPG trust model: {value}")
                raise ValueError(f"unsupported GnuPG trust option in {name}: {option}")
            if option == "trust-model":
                models.add(value)

    if before["trustdb.gpg"] is None:
        raise ValueError("missing GnuPG ownertrust database")
    if len(models) > 1:
        raise ValueError("conflicting GnuPG trust-model directives")
    if trust_stamp(original / "tofu.db") is not None:
        check_dormant_tofu(keyring, next(iter(models), "auto"))
    source_db = original / "public-keys.d" / "pubring.db"
    if (db_identity := trust_stamp(source_db)) is not None:
        if source_db.parent.is_symlink():
            raise ValueError("symlinked GnuPG public database directory")
        (keyring / "public-keys.d").mkdir()
        # SQLite may write a WAL index even with -readonly. The kernel denies
        # those writes at the source and allows the online backup only here.
        command(
            [
                "setpriv",
                "--no-new-privs",
                "--landlock-access",
                f"fs:{SQLITE_WRITES}",
                "--landlock-rule",
                f"path-beneath:{SQLITE_WRITES}:{keyring}",
                "sqlite3",
                "-batch",
                "-bail",
                "-init",
                "/dev/null",
                "-readonly",
                str(source_db),
                ".timeout 1000",
                ".backup public-keys.d/pubring.db",
            ],
            cwd=keyring,
            timeout=15,
        )
        if (trust_stamp(source_db) or ())[:2] != db_identity[:2]:
            raise ValueError("GnuPG public database was replaced during snapshot")
    if db_identity is None and not any(before[name] for name in PUBLIC_RINGS):
        raise ValueError("missing GnuPG public key store")
    if any(trust_stamp(source) != before[name] for name, source in sources.items()):
        raise ValueError("GnuPG trust files changed during snapshot")

    with (keyring / "gpg.conf").open("a") as config:
        config.write(
            "\nno-auto-key-import\nno-auto-key-retrieve\nauto-key-locate clear\n"
        )
    for name in PUBLIC_RINGS:
        public = keyring / name
        if public.exists():
            public.chmod(0o400)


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


def produce(paths: tuple[str, ...], mode: str) -> bytes:
    if mode == "paths":
        return b"".join(os.fsencode(path) + b"\0" for path in paths) + b"\0"
    return b"".join(
        os.fsencode(f"{os.path.basename(path)}\t{path}\n") for path in paths
    )


def run(mode: str, force: str, entries: list[str]) -> int:
    if force not in ("true", "false"):
        print(f"error: invalid force flag: {force}", file=sys.stderr)
        return 2
    if mode not in ("preview", "paths"):
        print("error: invalid planner output mode", file=sys.stderr)
        return 2

    published = Published()
    database = os.environ.get("REPO_DB")
    if database and Path(database).exists():
        try:
            published = read_records(Path(database))
        except OSError, subprocess.CalledProcessError, ValueError:
            print(
                f"error: unable to inspect repository database: {database}",
                file=sys.stderr,
            )
            return 1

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
        print(f"error: unable to read recipe metadata: {error}", file=sys.stderr)
        return 1
    if isinstance(selected, Diagnostic):
        print(selected.message, file=sys.stderr)
        return selected.status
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
    if isinstance(result, Diagnostic):
        print(result.message, file=sys.stderr)
        return result.status
    if isinstance(result, NeedHost):
        print("error: missing native planner snapshot", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(produce(result, mode))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("error: expected planner mode and force flag")
    sys.exit(run(sys.argv[1], sys.argv[2], sys.argv[3:]))
