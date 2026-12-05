# Use the OpenArsenal toolkit in your Arch package repository

## 1. Which files do I copy?

Copy [the consumer template](../examples/toolkit-consumer/) into the root of
**your own Git repository**. Keep the hidden paths. If you already have
`mise.toml` or `.gitignore`, merge the template entries instead of replacing
your files.

| Files to commit | What they do |
| --- | --- |
| [`mise.toml`](../examples/toolkit-consumer/mise.toml) | Selects the toolkit revision, installs uv through mise, and configures your packaging resources. |
| [`.mise/toolkit.py`](../examples/toolkit-consumer/.mise/toolkit.py) | Runs the two bootstrap tasks before the toolkit or its virtual environment exists. |
| [`.gitignore`](../examples/toolkit-consumer/.gitignore) | Keeps downloaded checkouts, environments, example resource directories, and build logs out of your Git history. |
| [`requested.txt` and `recipes/my-app/`](../examples/toolkit-consumer/) | Example selection and recipe. Replace these with your selection, `PKGBUILD` and `.SRCINFO`. |

## 2. Which values do I change?

- Set `REPO_NAME`, `REPO_BASE`, `REPO_DIR`, `REPO_DB`, and `REPO_SIG_LEVEL`
  for your archive directory, index, and pacman trust policy. The example
  requires trusted signatures. This setting prints the policy for pacman,
  it does not configure package signing. Configure signing separately.
- Set `CHROOT_BASE` and `CHROOT_DIR` for your build chroot. The filesystem
  must permit setuid binaries. If needed, set `CHROOT_PACMAN_CONF` to the
  pacman config used to seed the chroot. That does not override the effective
  **host** pacman DBPath or trust policy.
- Set `PACKAGES_DIR` and `PACKAGES_FILE` for your recipes and selection. Keep
  `PKGBUILDS_ROOT` at the consumer root. Match the ignore rules to any output
  paths you relocate inside the repository.
- Set `packaging_state_lock` to a name for your resources. Consumers sharing
  archives, a chroot, or the effective host sync DB must use the same lock
  name, maintenance UID, and mise state directory. Those locks do not cover
  direct native commands.
- Leave `toolkit_url` and the initial `toolkit_sha` as shipped to use
  OpenArsenal PR #82. If you intentionally use a trusted fork, use its HTTPS
  URL and a published full commit SHA. `toolkit_sha` is the only revision pin.
  Keep the kit's derived task path and bootstrap entries intact.

## 3. Which commands do I run?

Use Git, mise 2026.11.14 or newer, and a qualified x86-64 Arch/CachyOS system
with distro Python, the native build toolchain, and GnuPG/pacman trust configured.
Check the [toolkit prerequisites](../README.md#quick-start) before builds.
From the consumer root, run:

```sh
mise install
mise run toolkit:sync
mise run py:sync
```

In non-interactive runs, explicitly trust the reviewed consumer config first
with `mise trust` from the root. `mise install` installs uv, not the toolkit.
`toolkit:sync` shallow-fetches and verifies the declared SHA, reusing a matching
clean checkout. It trusts that checkout's mise config so `py:sync` can find the
checkout's pinned uv. The **next** mise invocation discovers its original tasks
and metadata. `py:sync` provisions from that checkout's unmodified `uv.lock`
using distro Python and libalpm. It does not create a consumer Python project.

Preview and build from the root, or let build select the package directory:

```sh
mise run doctor
mise run repo:config
mise run pkg:plan my-app
mise run pkg:build my-app
(cd recipes/my-app && mise run pkg:build)
```

The last two commands are alternatives. `repo:config` prints a stanza without
editing the host. `pkg:build` can use elevated privileges, create the chroot,
publish successful archives immediately, and refresh the host sync DB. The
consumer must configure its own repository and publish only to intended paths.

## Tasks in the consumer

`mise tasks ls` lists the public commands and `mise run pkg:build --help` shows
the original argument metadata. The template includes `doctor`, the `pkg:*`,
`repo:*`, `chroot:*`, and `py:*` task families, and `aur:import`. Hidden
workflow helpers are still usable by their callers. The `py:lint`, `py:fmt`
and `py:test` tasks operate on the toolkit itself and require the toolkit's
development environment. The template does not load OpenArsenal's root
config, Bats tasks, or publication defaults.

`check-installed` is deliberately excluded. It applies OpenArsenal's local
upstream-check workflow, not the consumer's repository provenance policy.
`pkg:select-installed` remains available and uses the consumer's configured
repository and selection file. `doctor`, `repo:config` and the already-created
chroot path still work before `py:sync`. Commands that need the Python
environment refuse if it is missing or stale. Normal build and repository
tasks do not fetch, change, or repair the toolkit.

## Update and sign the pin

Set `revision` to a reviewed full lowercase commit SHA or tag on the declared
remote. Prefer the SHA if you have already reviewed the exact commit. An
update can execute the target's provisioning task, so review the target before
running it. From the consumer root:

```sh
mise run toolkit:update "${revision:?set revision to a reviewed SHA or tag}"
git diff -- mise.toml
mise tasks validate
mise run pkg:plan
git add -- mise.toml
git diff --cached -- mise.toml
git commit -S -m "chore(toolkit): update OpenArsenal pin" -- mise.toml
```

The update verifies the candidate checkout, confirms mise chose **its** task
for `py:sync`, provisions at the final path, and checks the candidate's ready
environment. Only then does it replace the full SHA in `mise.toml`. Review
that one-line diff before committing it. If the candidate changes its uv
version, explicitly install its pinned uv with
`mise -C .toolkit/<candidate-sha> install aqua:astral-sh/uv` before retrying.
Update the consumer's uv version in `mise.toml` too, so fresh clones install the
matching tool.

Each revision has a separate checkout and `.venv`. New top-level commands read
the new pin. Nested mise calls use the actual parent task path, so an active
build or repository maintenance run keeps its original SHA. Never edit,
update in place, or move a managed checkout in use. Sync and update serialize
with each other in one worktree. Keep concurrent manual edits and Git writes to
`mise.toml` out of the update window.

## Roll back or recover

To roll back to the original known-good pin:

```sh
mise run toolkit:update d154f5733725fd5966356af71a02fe8f21ddcb72
git diff -- mise.toml
mise run pkg:plan
git commit -S -m "revert(toolkit): restore previous OpenArsenal pin" -- mise.toml
```

For later rollbacks, use the actual previously qualified SHA from consumer
history. The command reuses a retained clean checkout and validates its
environment. Old installations are retained by default with no automatic
pruning. A pin rollback does not restore package files, indexes, host caches,
chroots, or the selection file. [Phase 9 rollback scope](phase9-consumer-compatibility.md#rollback-and-scope)

A failed fetch, interrupted update, or failed candidate provisioning leaves
the selected pin alone until the final atomic replacement. Ignored
`.fetch-*` staging directories or an unready candidate may remain. If an
interrupted candidate needs explicit repair, inspect the error, fix its
prerequisite, then run
`mise -C .toolkit/<candidate-sha> run py:sync --rebuild` and repeat the update.
Sync and update refuse a dirty managed checkout instead of resetting it.

### When mise cannot discover even `toolkit:sync`

An edited included task TOML can fail parsing before mise starts any task.
**Wait for all builds, maintenance, setup, and updates in this worktree to
finish.** From the consumer root, run this in Bash. It reads the current
pin from the working `mise.toml`, moves only that SHA aside
under an ignored unique path, and restores the same revision without
resetting or deleting the damaged files.

```bash
set -e
pin=$(/usr/bin/python3 -IB -c 'import tomllib; print(tomllib.load(open("mise.toml", "rb"))["vars"]["toolkit_sha"])')
[[ $pin =~ ^[0-9a-f]{40}$ ]]
saved=$(mktemp -d .toolkit/recovery.XXXXXXXX)
mv -- ".toolkit/$pin" "$saved/checkout"
printf 'Preserved damaged checkout at %s/checkout\n' "$saved"
mise run toolkit:sync
mise run py:sync
mise run pkg:plan
```

Inspect the saved checkout separately. Its old virtual environment was moved
with it for preservation, not for use from the backup path.

## Maintainer qualification

On a non-root Arch/CachyOS host, run the template regression matrix with the
minimum and current qualified mise binaries:

```sh
tests/fixtures/toolkit-consumer/qualify.sh /path/to/mise-2026.11.14 /path/to/mise-2026.12.3
```

It reports the disposable lab path and JSONL logs. Each fresh consumer fetches
the PR #82 SHA from GitHub. Successor and fault tags are local test commits,
not published upgrades. The matrix uses real mise, Git, uv, the toolkit
planner and build worker, and the native Python environment. It stops the
build at a guarded `makechrootpkg` test double and blocks privileged
operations or package publication. This is distinct from [Phase 9's real
Arch chroot build](phase9-consumer-compatibility.md#real-arch-build-with-independent-git-and-pacman-state),
which actually built and published packages in a disposable systemd guest.
