# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import publication


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "stale",
        "ambiguous",
        "outside",
        "no-marker",
        "wrong-output",
        "partial-native",
        "partial-recipe",
    ],
)
def test_build_publishes_only_complete_fresh_split(tmp_path, monkeypatch, fault):
    repo = tmp_path / "repo"
    repo.mkdir()
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    info = recipe / ".SRCINFO"
    info.write_text("pkgname = one\npkgname = two\n")
    marker = tmp_path / "marker"
    marker.touch()
    os.utime(marker, ns=(10**9, 10**9))
    paths = [repo / f"{name}-2-1-any.pkg.tar.gz" for name in ("one", "two")]
    for path in paths:
        path.touch()
    old = repo / "one-9-1-any.pkg.tar.gz"
    old.touch()
    os.utime(old, ns=(1, 1))
    if fault == "stale":
        os.utime(paths[1], ns=(10**9, 10**9))
    elif fault == "ambiguous":
        (repo / "two-0-1-any.pkg.tar.gz").touch()
    elif fault == "outside":
        external = tmp_path / "outside"
        paths[1].rename(external)
        paths[1].symlink_to(external)
    elif fault == "no-marker":
        marker.unlink()
    elif fault == "partial-recipe":
        info.unlink()
        makepkg = tmp_path / "makepkg"
        makepkg.write_text("#!/bin/sh\necho 'pkgname = one'\nexit 42\n")
        makepkg.chmod(0o755)
    binfile = tmp_path / "pacman"
    binfile.write_text("""#!/bin/sh
name=${3##*/}
name=${name%%-*}
if [ "$FAULT" = wrong-output ] && [ "$name" = two ]; then name=two-extra; fi
echo "$name 2-1"
[ "$FAULT:$name" != partial-native:two ]
""")
    binfile.chmod(0o755)
    monkeypatch.setenv("FAULT", fault)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin")
    calls = []
    monkeypatch.setattr(
        publication, "native_write", lambda *args: calls.append(args) or 0
    )
    if fault == "ok":
        assert publication.publish_build(repo, "db", recipe, marker) == 0
        assert calls == [("repo-add", "db", list(map(str, paths)))]
    else:
        import subprocess

        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            publication.publish_build(repo, "db", recipe, marker)
        assert calls == []
