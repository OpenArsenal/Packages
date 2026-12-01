# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 5B contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys


def main() -> int:
    for key in ("REPO_NAME", "REPO_DIR", "REPO_SIG_LEVEL"):
        if not os.environ.get(key):
            print(f"error: {key} not set", file=sys.stderr)
            return 1
    print(
        f"[{os.environ['REPO_NAME']}]\nSigLevel = {os.environ['REPO_SIG_LEVEL']}\nServer = file://{os.environ['REPO_DIR']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
