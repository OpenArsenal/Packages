# OpenArsenal Packages

Arch Linux and CachyOS [package recipes](packages/) and [mise tasks](.mise/tasks/)
for building in a clean chroot and publishing to a local pacman repository.
Builds publish archives outside the checkout.

## Setup

Use an x86-64 Arch Linux or CachyOS host with Git, [mise](https://mise.jdx.dev/)
2026.11.14 or newer, distro Python, pacman with libalpm 16, base-devel, Ninja,
devtools, pacman-contrib and nvchecker. Use a maintenance account with sudo
access for chroot and host operations.

```sh
git clone https://github.com/OpenArsenal/Packages.git
cd Packages
mise install
mise run doctor
mise run py:sync --dev
mise run doctor --python
```

**Mise installs the pinned uv.** During `py:sync`, uv installs managed CPython
3.14 if needed, creates `.venv` and installs the dependencies from
[`uv.lock`](uv.lock). It builds pyalpm against the host’s libalpm.
Omit `--dev` if you don’t need Ruff. Distro Python runs the bootstrap,
standalone tasks and isolated host checks.

**Upgrading from the distro-based environment?** Rebuild once from the
toolkit checkout. The same command handles changes to the interpreter,
libalpm or dependency files and adds Ruff to a runtime-only environment.

```sh
mise run py:sync --dev --rebuild
mise run doctor --python
```

Rebuilding saves the previous environment under `.venv-backup.*/.venv`.
If the environment is busy, wait for active tasks to finish. Operational
tasks never install or repair Python.

## Configure the repository

Copy [`.env.example`](.env.example) to `.env` for local overrides. Check
[`.mise/config.toml`](.mise/config.toml) for all settings.

| Setting | Default |
| --- | --- |
| `PACKAGES_DIR` | `packages/` in the checkout |
| `PACKAGES_FILE` | `.packages` in the checkout |
| `REPO_NAME` | `openarsenal` |
| `REPO_BASE` | `/srv/pacman/repos/openarsenal` |
| `REPO_ARCH` | `x86_64_v3` |
| `REPO_DIR` | `$REPO_BASE/$REPO_ARCH` |
| `REPO_DB` | `$REPO_DIR/$REPO_NAME.db.tar.zst` |
| `CHROOT_DIR` | `/var/lib/archbuild/openarsenal-x86_64_v3` |
| `REPO_SIG_LEVEL` | `Optional TrustAll` |

Run `mise run repo:config` to print the stanza for `/etc/pacman.conf`.
Review it before adding it to pacman. The default allows unsigned packages
and signatures from untrusted keys. Set an appropriate signature policy
before sharing a repository.

The planner reads pacman’s effective configuration and checks private
copies of repository data. It stops if it cannot verify required trust.
It supports traditional and keyboxd stores under `GPGDir`. External or
multiple keyrings, alternate trust databases, symlinked trust files and
active TOFU are unsupported.

## Plan and build

Review recipes before using them. Both `makepkg --printsrcinfo` and version
checks can run code from the checkout.

```sh
mise run pkg:plan arch-mcp
mise run pkg:build arch-mcp
```

`pkg:plan` prints the build order. `pkg:build` provisions the repository and
chroot as needed, builds missing dependencies and **publishes each successful
build immediately**. A later failure can leave earlier packages published.
Use `--force` to rebuild a selected version already in the repository.

A single-package build refreshes the requested recipe’s `.SRCINFO` before
resolving dependencies. It stops if the requested output disappears or
changes provider. Metadata edits remain in the checkout if planning fails.

For a single HTTPS archive with unchanged checksums, a version-only change
in both URL path and download filename can trigger `updpkgsums`. Review
the source first. A newly calculated checksum cannot establish authenticity.
For other changes, review **all** sources before explicitly running
`mise run pkg:build arch-mcp --refresh-checksums`. Planning, selection builds
and automatically added dependencies skip this refresh.

### Build a selection

Put one recipe directory name per line in `.packages`. Blank lines and
`#` comments are allowed. To generate the list from installed packages,
configure the repository in pacman, preview the selection, then save it.

```sh
mise run pkg:select-installed --dry-run
mise run pkg:select-installed
mise run pkg:plan
mise run pkg:build-selected
```

If installed metadata is incomplete, the selector preserves the saved list.

## Check and update recipes

```sh
mise run check-installed --strict
mise run pkg:update --list-outdated
mise run pkg:update --apply arch-mcp
```

- `check-installed` is read-only. With `--strict`, skipped and inconclusive checks fail.
- `pkg:update` checks explicit names, then a nonempty selection if no names were given. With neither, it checks all recipes with `.nvchecker.toml`.
- `--list-outdated` prints package names after a complete check. Use `--json` for structured results.
- `--apply` stages release updates and regenerates `.SRCINFO`. Review the diff before committing. For Git sources using `use_commit = true`, follow the reported `pkg:build --force` command to regenerate the version and publish the rebuild.

Use the standalone Chrome recipes for Stable, Beta, Dev and Canary. When
migrating from an older bundled Chrome/FFmpeg package, back up the browser
profile, review pacman’s replacement prompt and refresh the selection.
For Vivaldi codecs, run `bash packages/vivaldi-ffmpeg/update-ffmpeg-ref.sh --latest`
from the checkout, review the changes and build `vivaldi-ffmpeg`. Direct
updaters run outside the mise lock.

## Repository and chroot maintenance

| Preview | What happens when you omit `--dry-run` |
| --- | --- |
| `mise run repo:update --dry-run` | Index the newest matching archives |
| `mise run repo:clean --dry-run` | Remove database entries no longer produced by local recipes |
| `mise run repo:prune --dry-run` | Remove unindexed and old archives, keeping two versions per indexed package by default |

**`mise run repo:maintain` applies all three operations and refreshes the host
sync database.** Run the previews first. Use `chroot:update` to provision or
update the build chroot. `chroot:destroy` asks for confirmation before removing it.

Use the same maintenance account and mise state directory for operations
on shared resources. Manual pacman commands, standalone scripts and other
users or hosts can bypass the task lock. Stop other writers before inspecting
recovery paths. Restore matching recipe files or retained archives and
signatures before retrying.

## Development

```sh
mise tasks
mise tasks validate
mise run fmt --check
mise run lint
```

Run tasks by name through mise. Other checkouts can include the pinned
toolkit’s `.mise/tasks` directory via `task_config.includes`. Set
`run_auto_install = false` under `[settings.task]`, supply consumer paths
and signature policy, and share `vars.packaging_state_lock` for shared
resources. Provision Python in the toolkit checkout.

Keep `PKGBUILD` and `.SRCINFO` in sync. Include verification notes in
[pull requests](https://github.com/OpenArsenal/Packages/pulls) and report
problems in [GitHub Issues](https://github.com/OpenArsenal/Packages/issues).

## Licensing

The native Python toolkit and its task entrypoints carry SPDX notices for
[GPL-3.0-or-later](LICENSES/GPL-3.0-or-later.txt). This also covers the two
package-local codec forwarding scripts. The pinned pyalpm source retains its
[authors’ notices](https://github.com/archlinux/pyalpm/blob/538375f2d265830fda17d64f511aec0c12602376/AUTHORS)
and [license](https://github.com/archlinux/pyalpm/blob/538375f2d265830fda17d64f511aec0c12602376/LICENSE).

There is no repository-wide license. Recipes, patches, vendor files and
other scripts retain their own terms. Each `PKGBUILD` license declaration
describes the packaged software. Preserve notices and review distribution
rights and corresponding-source requirements before distributing binaries.
