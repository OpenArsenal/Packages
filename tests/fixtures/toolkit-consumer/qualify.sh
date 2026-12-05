#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Guarded consumer qualification on non-root Arch/CachyOS.
set -euo pipefail
test "$(id -u)" != 0
minimum=$(realpath "${1:?pass the mise 2026.11.14 executable}")
current=$(realpath "${2:?pass the mise 2026.12.3 executable}")
here=$(cd -- "$(dirname -- "$0")" && pwd)
lab=$(mktemp -d "${TMPDIR:-/tmp}/openarsenal-toolkit-consumer.XXXXXXXX")
printf 'Disposable lab and logs: %s\n' "$lab"
cp -a "$here/../../../examples/toolkit-consumer" "$lab/consumer-template"
cd "$lab"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME='Toolkit fixture' GIT_AUTHOR_EMAIL=fixture@example.invalid
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

git init -qb main consumer-template
git -C consumer-template add .
git -C consumer-template commit -qm 'Add disposable consumer'

pin=d154f5733725fd5966356af71a02fe8f21ddcb72
git init -q upstream
(
    cd upstream
    git fetch -q --depth=1 --no-tags https://github.com/OpenArsenal/Packages.git "$pin"
    git switch -q --detach "$pin"

    sed -i 's/Build one package and its local dependencies/Build one package and its local dependencies (test upgrade)/' .mise/tasks/pkg/build
    git commit -qam 'Change task help to identify the test upgrade'
    git tag -a test-v2 -m 'Disposable qualification tag'

    printf '\nthis is not valid toml\n' >> uv.lock
    git commit -qam 'Break the toolkit lockfile'
    git tag test-bad-lock

    git switch -q --detach "$pin"
    git rm -q .mise/tasks/py/sync
    git commit -qm 'Remove the candidate py:sync task'
    git tag test-missing-sync

    git switch -q --detach "$pin"
    cat > .mise/tasks/py/sync <<'SYNC'
#!/usr/bin/sh
set -eu
mkdir -p .venv/bin
ln -s /usr/bin/python .venv/bin/python
printf '{}\n' > .venv/.toolkit-ready
SYNC
    git commit -qam 'Return success with a fake readiness stamp'
    git tag test-fake-ready
)

for scope in root package; do
    /usr/bin/python3 -IB "$here/replay.py" "$lab" 2026.11.14 "$scope" "$minimum"
    /usr/bin/python3 -IB "$here/replay.py" "$lab" 2026.12.3 "$scope" "$current"
done
