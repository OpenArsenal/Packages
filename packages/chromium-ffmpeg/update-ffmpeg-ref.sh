#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
here="$(cd -- "$(dirname -- "$0")" && pwd -P)" || exit 1
exec /usr/bin/env -u LD_LIBRARY_PATH -u LD_PRELOAD -u LD_AUDIT /usr/bin/python3 -IB "$here/../../.mise/lib/pkg/codec.py" "$here" "$@"
