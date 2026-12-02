# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import base64
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
from records import read_packages


def test_native_signed_publication_and_remove(tmp_path):
    repo = tmp_path / "served"
    repo.mkdir()
    db = repo / "explicit.db.tar.zst"
    fixture = tmp_path / "native"
    (fixture / "local").mkdir(parents=True)
    (fixture / "local/ALPM_DB_VERSION").write_text("9\n")
    gpg = tmp_path / "gpg"
    gpg.mkdir(mode=0o700)
    conf = tmp_path / "pacman.conf"
    conf.write_text(
        f"[options]\nArchitecture = auto\nDBPath = {fixture}\nGPGDir = {gpg}\nSigLevel = Never\n"
    )
    binary = tmp_path / "pacman"
    binary.write_text(f'#!/bin/sh\nexec /usr/bin/pacman --config "{conf}" "$@"\n')
    binary.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:/usr/bin",
        "REPO_DIR": str(repo),
        "REPO_DB": str(db),
        "REPO_NAME": "explicit",
        "PACKAGES_DIR": str(tmp_path / "recipes"),
        "GNUPGHOME": str(gpg),
        "LC_ALL": "C",
        "usage_include_sigs": "true",
    }
    recipe = tmp_path / "recipes/renamed"
    recipe.mkdir(parents=True)
    (recipe / "PKGBUILD").touch()
    (recipe / ".SRCINFO").write_text("pkgname = demo\n")

    def run(*args, **extra):
        return subprocess.run(
            args, env={**env, **extra}, cwd=tmp_path, capture_output=True, check=True
        ).stdout

    try:
        run(
            "gpg",
            "--batch",
            "--passphrase",
            "",
            "--quick-generate-key",
            "fixture <fixture@example.invalid>",
            "ed25519",
            "sign",
            "1d",
        )
        for name in ("demo", "extra"):
            package = repo / f"{name}-1-1-any.pkg.tar.gz"
            data = (
                f"pkgname = {name}\npkgbase = {name}\npkgver = 1-1\npkgdesc = fixture\nurl = https://example.invalid\n"
                "builddate = 1\npackager = Fixture\nsize = 4\narch = any\nlicense = MIT\nprovides = virtual=1\n"
            ).encode()
            with tarfile.open(package, "w:gz") as stream:
                info = tarfile.TarInfo(".PKGINFO")
                info.size = len(data)
                stream.addfile(info, io.BytesIO(data))
            run("gpg", "--batch", "--detach-sign", package)
        task = ROOT / ".mise/tasks/repo"
        preview = run(task / "update", usage_dry_run="true")
        assert preview.splitlines() == [
            os.fsencode(repo / f"{n}-1-1-any.pkg.tar.gz") for n in ("demo", "extra")
        ]
        assert not db.exists()
        run(task / "update")
        records = read_packages(db)
        assert {(r.name, r.version, r.provides) for r in records} == {
            (n, "1-1", ("virtual=1",)) for n in ("demo", "extra")
        }
        desc = run("bsdtar", "-xOf", db, "demo-1-1/desc")
        assert (
            base64.b64encode((repo / "demo-1-1-any.pkg.tar.gz.sig").read_bytes())
            in desc
        )
        assert run(task / "clean", usage_dry_run="true") == b"extra\n"
        run(task / "clean")
        assert [p.name for p in read_packages(db)] == ["demo"]
        for package in repo.glob("*.pkg.tar.gz"):
            run("gpg", "--batch", "--verify", str(package) + ".sig", package)
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env=env, check=False)
