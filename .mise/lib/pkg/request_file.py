# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 and Phase 8 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
from pathlib import Path


def read_requested(selection: str) -> list[str]:
    file = Path(selection)
    if os.path.isfile(selection):
        try:
            lines = file.read_bytes().split(b"\n")
        except OSError:
            raise ValueError(f"unable to read package selection: {selection}") from None
        names = [
            os.fsdecode(name)
            for line in lines
            if (name := line.split(b"#", 1)[0].strip())
        ]
    elif (
        not os.path.lexists(selection)
        and file.parent.is_dir()
        and os.access(file.parent, os.X_OK)
        and not selection.endswith("/")
    ):
        names = []
    else:
        raise ValueError(f"invalid package selection file: {selection}")
    return names
