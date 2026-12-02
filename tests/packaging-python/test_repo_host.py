# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 7 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".mise/lib/repo"))
import host


@pytest.mark.parametrize(
    "value", ["", "/", "////", "relative", "/db\n/other", "symlink", "failure"]
)
def test_refresh_aborts_before_invalidation(tmp_path, monkeypatch, value):
    if value == "symlink":
        (tmp_path / "sync").symlink_to(tmp_path / "outside")
        value = str(tmp_path)
    binary = tmp_path / "pacman-conf"
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$VALUE"\n[ "$VALUE" != failure ]\n')
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("VALUE", value)
    monkeypatch.setattr(
        host, "root_command", lambda *args: pytest.fail(f"privileged call {args}")
    )
    with pytest.raises(ValueError):
        host.refresh("demo")


def test_invalidation_failure_prevents_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(
        host.subprocess, "check_output", lambda args: os.fsencode(tmp_path)
    )
    calls = []

    def denied(*args):
        calls.append(args)
        return 42

    monkeypatch.setattr(host, "root_command", denied)
    with pytest.raises(ValueError, match="failed to invalidate"):
        host.refresh("demo")
    assert calls == [
        (
            "rm",
            "-f",
            "--",
            *(
                tmp_path / "sync" / f"demo.{s}"
                for s in ("db", "db.sig", "files", "files.sig")
            ),
        )
    ]
