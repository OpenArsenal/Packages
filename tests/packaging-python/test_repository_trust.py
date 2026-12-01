# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 3 contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from planner_reference import ROOT
from test_native import snapshot
from test_planner_cli import archive, desc, fixture

sys.path.insert(0, str(ROOT / ".mise/scripts"))

import planner_cli
from planner_cli import copy_trust, native_availability
from planner_core import Diagnostic, Failure

FROZEN_TIME = "20190101T000000"
VALIDITY = {
    "trusted": True,
    "unknown": False,
    "untrusted": False,
    "revoked": False,
    "expired": False,
    "invalid": False,
    "required-missing": False,
    "optional-missing": True,
}
REQUEST = "real>=2"


def gpg(home, *args, data=None):
    return subprocess.run(
        ["gpg", "--homedir", str(home), "--batch", *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=20,
    ).stdout


def stop(home):
    subprocess.run(
        ["gpgconf", "--homedir", str(home), "--kill", "all"],
        check=True,
        timeout=10,
    )


def make_signer(home, fixture_name, *, expires=False):
    home.mkdir(mode=0o700)
    frozen = ["--faked-system-time", FROZEN_TIME] if expires else []
    gpg(
        home,
        *frozen,
        "--pinentry-mode",
        "loopback",
        "--passphrase",
        "",
        "--quick-gen-key",
        f"{fixture_name} <test@example.invalid>",
        "ed25519",
        "sign",
        "1d" if expires else "0",
    )
    fpr = gpg(home, "--with-colons", "--list-keys").decode().split("fpr:::::::::")[1]
    return fpr.split(":", 1)[0]


@pytest.fixture(scope="module")
def signers(tmp_path_factory):
    work = tmp_path_factory.mktemp("keys")
    keys = {}
    try:
        for kind in ("normal", "revoked", "expired", "other"):
            home = work / kind
            keys[kind] = home, make_signer(home, kind, expires=kind == "expired")
        yield keys
    finally:
        for home, _ in keys.values():
            stop(home)


def trust(home, public_key, fingerprint=None):
    gpg(home, "--import", data=public_key)
    if fingerprint:
        gpg(home, "--import-ownertrust", data=f"{fingerprint}:6:\n".encode())


def assert_result(config, expected):
    result = native_availability((REQUEST,), config=config)[REQUEST]
    if expected:
        assert result is True
    else:
        assert isinstance(result, Diagnostic)
        assert result.kind == Failure.NATIVE


def pacman_list(conf):
    return subprocess.run(
        [
            "pacman",
            "--config",
            str(conf),
            "--logfile",
            str(conf.parent / "pacman.log"),
            "--ask",
            "64",
            "--sync",
            "--list",
            "other",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )


def configure_keyring(home, keyboxd):
    (home / "common.conf").write_text("use-keyboxd\n" if keyboxd else "# file backed\n")
    (home / "pubring.gpg").touch()  # Also checked by libalpm in keyboxd mode.


@pytest.mark.parametrize("keyboxd", [False, True], ids=["traditional", "keyboxd"])
@pytest.mark.parametrize("case", VALIDITY)
def test_native_trust_matrix(tmp_path, monkeypatch, signers, keyboxd, case):
    policy = "Optional" if case == "optional-missing" else "Required"
    sync, conf = fixture(tmp_path, f"SigLevel = PackageNever Database{policy}")
    keyring = tmp_path / "keyring"
    custom = tmp_path / "custom trust"
    keyring.rename(custom)
    conf.write_text(conf.read_text().replace(str(keyring), str(custom)))
    configure_keyring(custom, keyboxd)
    kind = case if case in ("expired", "revoked") else "normal"
    signer, fingerprint = signers[kind]
    public = gpg(signer, "--export")
    revocation = None
    if case == "revoked":
        cert = (signer / f"openpgp-revocs.d/{fingerprint}.rev").read_bytes()
        revocation = cert.split(b":-----BEGIN PGP PUBLIC KEY BLOCK-----", 1)[1]
        revocation = b"-----BEGIN PGP PUBLIC KEY BLOCK-----" + revocation
    try:
        # Refresh a real native trust cache against the fixture key only.
        if case == "unknown":
            trust(custom, gpg(signers["other"][0], "--export"))
        else:
            trust(custom, public, None if case == "untrusted" else fingerprint)
        archive(sync / "info.db")  # An empty signed repo still has to verify.
        for db in sync.glob("*.db"):
            if db.name == "info.db" and case.endswith("-missing"):
                continue
            frozen = ["--faked-system-time", FROZEN_TIME] if case == "expired" else []
            gpg(signer, *frozen, "--detach-sign", str(db))
        if revocation:
            gpg(custom, "--import", data=revocation)
        if case == "invalid":
            archive(sync / "info.db", **{"replacement-1-1": desc("replacement")})
        expected = VALIDITY[case]
        oracle = pacman_list(conf)
        assert (oracle.returncode == 0) is expected, oracle.stderr
        if expected:
            assert "other real 3-1" in oracle.stdout
        temp = tmp_path / "snapshots"
        temp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp))
        created = []

        def track_temp(*args, **kwargs):
            directory = tempfile.TemporaryDirectory(*args, **kwargs)
            created.append(Path(directory.name))
            return directory

        monkeypatch.setattr(planner_cli, "TemporaryDirectory", track_temp)
        before = snapshot(tmp_path)
        assert_result(conf, expected)
        assert snapshot(tmp_path) == before
        assert len(created) == 2 and not any(path.exists() for path in created)
    finally:
        stop(custom)


def test_preserves_nondefault_configuration_policy(tmp_path, signers):
    sync, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseRequired")
    keyring = tmp_path / "keyring"
    configure_keyring(keyring, True)
    signer, fingerprint = signers["normal"]
    (keyring / "gpg.conf").write_text(
        f"trust-model pgp\ntrusted-key {fingerprint[-16:]}\n"
    )
    try:
        # Trust comes only from configuration, not an ownertrust import.
        trust(keyring, gpg(signer, "--export"))
        for db in sync.glob("*.db"):
            gpg(signer, "--detach-sign", str(db))
        oracle = pacman_list(conf)
        assert oracle.returncode == 0, oracle.stderr
        before = snapshot(tmp_path)
        assert_result(conf, True)
        assert snapshot(tmp_path) == before
    finally:
        stop(keyring)


def test_unsigned_optional_caches_do_not_require_trust_data(tmp_path):
    _, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseOptional")
    assert pacman_list(conf).returncode == 0
    before = snapshot(tmp_path)
    assert_result(conf, True)
    assert snapshot(tmp_path) == before


def test_honors_explicit_repository_trust_policy(tmp_path, signers):
    sync, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseNever")
    keyring = tmp_path / "keyring"
    configure_keyring(keyring, True)
    signer, _ = signers["normal"]
    try:
        trust(keyring, gpg(signer, "--export"))  # Known but untrusted.
        gpg(signer, "--detach-sign", str(sync / "other.db"))
        policy = conf.read_text().replace(
            "[other]\n",
            "[other]\nSigLevel = PackageNever DatabaseRequired DatabaseTrustAll\n",
        )
        for source, expected in (
            (policy, True),
            (policy.replace("TrustAll", "TrustedOnly"), False),
        ):
            conf.write_text(source)
            oracle = pacman_list(conf)
            assert (oracle.returncode == 0) is expected, oracle.stderr
            before = snapshot(tmp_path)
            assert_result(conf, expected)
            assert snapshot(tmp_path) == before
    finally:
        stop(keyring)


def test_external_keyring_is_detected_not_silently_dropped(tmp_path, signers):
    sync, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseRequired")
    keyring = tmp_path / "keyring"
    configure_keyring(keyring, False)
    outside = tmp_path / "external.gpg"
    signer, fpr = signers["normal"]
    try:
        (keyring / "gpg.conf").write_text(
            f"no-default-keyring\nkeyring {outside}\ntrusted-key {fpr[-16:]}\n"
        )
        trust(keyring, gpg(signer, "--export"), fpr)
        for db in sync.glob("*.db"):
            gpg(signer, "--detach-sign", str(db))
        assert outside.stat().st_size > 0
        native = pacman_list(conf)
        assert native.returncode == 0, native.stderr
        before = snapshot(tmp_path)
        result = native_availability((REQUEST,), config=conf)[REQUEST]
        assert isinstance(result, Diagnostic)
        assert result.kind == Failure.NATIVE
        assert "unsupported GnuPG trust option" in result.message
        assert snapshot(tmp_path) == before
    finally:
        stop(keyring)


@pytest.mark.parametrize("problem", ["missing", "unreadable", "symlink"])
def test_unusable_trust_fails_closed(tmp_path, signers, problem):
    sync, conf = fixture(tmp_path, "SigLevel = PackageNever DatabaseRequired")
    keyring = tmp_path / "keyring"
    configure_keyring(keyring, False)
    signer, fingerprint = signers["normal"]
    try:
        trust(keyring, gpg(signer, "--export"), fingerprint)
        for db in sync.glob("*.db"):
            gpg(signer, "--detach-sign", str(db))
        trustdb = keyring / "trustdb.gpg"
        if problem == "missing":
            trustdb.unlink()
        elif problem == "unreadable":
            trustdb.chmod(0)
        elif problem == "symlink":
            trustdb.rename(keyring / "other.db")
            trustdb.symlink_to("other.db")
        assert_result(conf, False)
    finally:
        stop(keyring)


def test_copy_keyboxd_with_uncommitted_wal(tmp_path, signers):
    keyring = tmp_path / "keyring"
    keyring.mkdir(mode=0o700)
    configure_keyring(keyring, True)
    signer, fpr = signers["normal"]
    try:
        trust(keyring, gpg(signer, "--export"), fpr)
    finally:
        stop(keyring)
    target = tmp_path / "snapshot"
    target.mkdir(mode=0o700)
    secrets = keyring / "private-keys-v1.d"
    secrets.mkdir(exist_ok=True)
    (secrets / "not-for-the-snapshot.key").write_bytes(b"synthetic private sentinel")
    database = keyring / "public-keys.d/pubring.db"
    with closing(sqlite3.connect(database, autocommit=True)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE test_only (version INT)")
        writer.execute("INSERT INTO test_only VALUES (1)")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO test_only VALUES (2)")
        before = snapshot(keyring)
        copy_trust(keyring, target)
        assert snapshot(keyring) == before
        assert not (target / "private-keys-v1.d").exists()
        copy = target / "public-keys.d/pubring.db"
        with closing(sqlite3.connect(copy)) as db:
            assert db.execute("SELECT version FROM test_only").fetchall() == [(1,)]
        writer.execute("ROLLBACK")
