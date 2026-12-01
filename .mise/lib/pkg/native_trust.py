# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture supported public GnuPG state for private native inspections."""

import os
import stat
import subprocess
from pathlib import Path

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
