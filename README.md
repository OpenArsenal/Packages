# OpenArsenal Packages

OpenArsenal's Arch Linux and CachyOS package recipes, with tooling to build and maintain a local pacman repository.

This repository keeps package sources under [`packages/`](packages/) and uses [mise](https://mise.jdx.dev/) tasks to plan local dependencies, build packages in a clean chroot, check upstream versions, and maintain the repository database. **Published package archives live outside the Git checkout**; this repository is not a hosted binary mirror or an npm package.

[![Tests](https://github.com/OpenArsenal/Packages/actions/workflows/tests.yml/badge.svg)](https://github.com/OpenArsenal/Packages/actions/workflows/tests.yml)

## Quick start

You need Git and [mise](https://mise.jdx.dev/) 2026.11.14 or newer installed. These first steps are non-destructive and do not require an Arch host:

```sh
git clone https://github.com/OpenArsenal/Packages.git
cd Packages
mise install
cp .env.example .env
mise run repo:config
```

With the default configuration, the last command prints the pacman repository stanza:

```ini
[openarsenal]
SigLevel = Optional TrustAll
Server = file:///srv/pacman/repos/openarsenal/x86_64_v3
```

`mise install` installs pinned **Bats-core**, **ShellCheck**, and **uv**. If you only need packaging, use `mise install aqua:astral-sh/uv`. Installing tools does not fetch test libraries. The `.env` file is for machine-local overrides and is ignored by Git. Printing the stanza does **not** edit your host's `/etc/pacman.conf`.

To build packages, use an **Arch Linux or CachyOS host** with the Arch packaging toolchain and root access via `sudo` (or a root shell). Check the required commands before building:

```sh
mise run doctor
```

The doctor checks for `makepkg`, `pkgctl`, `mkarchroot`, `makechrootpkg`, `repo-add`, `repo-remove`, `nvchecker`, and other tools used by the workflows. See [`.mise/tasks/doctor`](.mise/tasks/doctor) for the full list.

The planner, installed-version checker, and `pkg:update` (including release-only
checks) require the toolkit's native Python environment. From the toolkit checkout, run `mise run py:sync` and check it
with `mise run doctor --python`. Add `--dev` for linting and tests. A healthy
setup is left alone. To replace an existing environment explicitly, use
`mise run py:sync --rebuild` (add `--dev` to keep the development tools).
Builds hold a shared lease on the toolkit environment from planning through
publication and the final host refresh. During a native build,
`py:sync --rebuild` reports that the environment is busy and leaves it intact.
Retry after the build finishes, fails or is interrupted.
Operational tasks never install or repair the environment.
See the [setup and recovery instructions](docs/packaging-toolkit-roadmap.md#phase-5a-handoff--python-entrypoints-and-setup).

If you maintain a separate Arch package repository, use the
[consumer template and operator guide](docs/toolkit-consumer.md) to pin and
upgrade the shared tasks with mise.

## Build a package

For example, to inspect and build the existing `arch-mcp` recipe:

```sh
mise run pkg:plan arch-mcp
mise run pkg:build arch-mcp
```

`pkg:plan` shows which local recipes are needed. `pkg:build` provisions the repository directory and clean build chroot if necessary, builds missing local dependencies, and **publishes successful archives immediately** to the configured pacman database. It can require elevated privileges and changes files outside the checkout.

Use `mise run pkg:build arch-mcp --force` to rebuild an already-published version. To build an existing package selection instead, run `mise run pkg:build-selected` (see below).

## Configuration and repository layout

Defaults are defined in [`.mise/config.toml`](.mise/config.toml); copy [`.env.example`](.env.example) to `.env` to override them for your machine.

When planning needs verified host repository data, `pacman-conf` supplies
the effective signature policy and `GPGDir`. Standard traditional and
keyboxd stores are supported at that directory, including a custom path.
External, primary, and multiple public keyrings, alternate trust database
paths, symlinked trust files, active TOFU, and owner-provided trust replicas
are not supported. A dormant TOFU database can be omitted only when
GnuPG's model is established as non-TOFU. If required trust cannot be
verified, planning reports an inspection error and does not provision or
publish. The toolkit does not change your trust configuration or fall back
to Bash. [Compatibility matrix](docs/packaging-toolkit-roadmap.md#external-keyring-complexity-checkpoint).

| Setting | Default | Purpose |
| --- | --- | --- |
| `REPO_NAME` | `openarsenal` | pacman repository name |
| `REPO_BASE` | `/srv/pacman/repos/openarsenal` | Published repository base directory |
| `REPO_ARCH` | `x86_64_v3` | Architecture-specific repository subdirectory |
| `REPO_DIR` | `$REPO_BASE/$REPO_ARCH` | Where archives and database files are stored |
| `REPO_DB` | `$REPO_DIR/openarsenal.db.tar.zst` | pacman repository database |
| `CHROOT_BASE` | `/var/lib/archbuild` | Clean-build chroot parent directory |
| `CHROOT_DIR` | `$CHROOT_BASE/openarsenal-x86_64_v3` | Disposable build chroot |
| `PACKAGES_FILE` | `.packages` at the repository root | Local package selection, ignored by Git |
| `REPO_SIG_LEVEL` | `Optional TrustAll` | Signature policy emitted by `repo:config` |

`PKGDEST` defaults to `REPO_DIR`, so build outputs go straight to the published repository. With the defaults, the repository files live at:

```text
/srv/pacman/repos/openarsenal/x86_64_v3/
├── openarsenal.db.tar.zst
├── openarsenal.files.tar.zst
└── *.pkg.tar.zst
```

The pacman database may also have its normal `.db` and `.files` links. There is intentionally no `repo/` directory in this Git tree.

| In this checkout | Contains |
| --- | --- |
| [`packages/`](packages/) | Per-package `PKGBUILD`, `.SRCINFO`, and optional `.nvchecker.toml`, patches, hooks, or update scripts |
| [`.mise/config.toml`](.mise/config.toml), [`.mise/tasks/`](.mise/tasks/) | Configuration and packaging/maintenance commands |
| [`packages/mise.toml`](packages/mise.toml) | Package-specific test task entrypoints |
| [`tests/bats/`](tests/bats/) | Shared packaging-tool tests |
| [`tests/contracts/`](tests/contracts/) | Universal package checks and registered capability contracts |
| [`tests/packages/`](tests/packages/) | Package-specific Bats regressions |
| [`.github/workflows/tests.yml`](.github/workflows/tests.yml) | CI tests; not a package publisher |

**Signature policy:** `Optional TrustAll` allows packages without trusted signatures. It is the current local-repository default, **not a recommended setting for untrusted third-party repositories**. Review and set `REPO_SIG_LEVEL` to suit your trust model before distributing packages.

## Common maintenance workflows

### Select and build packages

The optional `.packages` file contains one package directory name per line (blank lines and `#` comments are accepted). To generate it from packages installed from the configured OpenArsenal repository:

```sh
mise run pkg:select-installed --dry-run
mise run pkg:select-installed
mise run pkg:build-selected
```

`pkg:select-installed` requires the repository to be configured and available to
the host's pacman installation. If it cannot inspect a candidate's local
package metadata completely, it stops without replacing the saved selection.
Check a selection's build order with `mise run pkg:plan` (without a package
argument).

### Check upstream updates

Packages with `.nvchecker.toml` can be checked and updated through `pkgctl`:

```sh
mise run pkg:update arch-mcp
mise run pkg:update --apply arch-mcp
```

Without package arguments, `pkg:update` checks entries in `.packages` **if that file selects packages**; otherwise it checks all recipes with `.nvchecker.toml`. `--apply` modifies release-based recipes and regenerates `.SRCINFO`, so review the resulting diff before committing. For Git recipes configured with `source = "git"` and `use_commit = true`, the checker compares the upstream commit with the abbreviated commit in `pkgver` rather than ordering hashes as versions. `--apply` reports changed Git recipes with a `mise run pkg:build <package> --force` command instead of overwriting their generated versions with raw commit hashes. Run that command to rebuild and publish the Git package; its `pkgver()` computes the new version during the build. `--list-outdated` and `--json` also use the commit-aware comparison.

### Google Chrome release channels

OpenArsenal maintains independent `google-chrome`, `google-chrome-beta`,
`google-chrome-dev` (Google's Debian `unstable` channel), and
`google-chrome-canary` recipes. Each downloads Google's versioned Linux
archives directly and tracks its corresponding entry in Google's Debian
package index. These recipes do not import AUR changes during updates.
Initial archive hashes and the locally vendored Google terms snapshot were
seeded from the corresponding AUR packaging; makepkg checks the pinned
hashes at build time. Stable, Beta, and Dev declare x86_64 and aarch64;
Canary currently declares x86_64 only.

```sh
mise run pkg:update --verbose google-chrome google-chrome-beta google-chrome-dev google-chrome-canary
mise run pkg:update --apply google-chrome
mise run pkg:build google-chrome
```

The older `google-chrome-ffmpeg` and `google-chrome-canary-ffmpeg` recipes
bundled the browser itself, despite their names. They have been retired in
favor of the standalone browser recipes. Chrome ships its own media support;
do not install a replacement shared library without evidence that the
official browser loads it. The standalone browser recipes retain their
legacy conflict/replacement declarations for migration. After migrating,
refresh the package selection and preview stale published entries with
`mise run repo:clean --dry-run` before cleaning the repository.

To migrate Stable, build and publish `google-chrome`, close Chrome, then
install the new package from the configured local repository. For the
default repository name:

```sh
mise run pkg:build google-chrome
sudo pacman -S openarsenal/google-chrome
pacman -Qo /usr/bin/google-chrome-stable
mise run pkg:select-installed
```

The new browser declares a conflict and replacement for its matching legacy
bundled package. Review pacman's transaction before accepting it. Chrome's
user profile is outside the package payload and is not removed by this
migration; back it up before switching. Canary has the equivalent migration
from `google-chrome-canary-ffmpeg` to `google-chrome-canary`.

### Vivaldi media codecs

`vivaldi-ffmpeg` remains a separate expanded-codec library. It provides and
conflicts with Arch's `vivaldi-ffmpeg-codecs`, without replacing any
browser-owned executable or the browser's unversioned library. Its package
version records the FFmpeg release, Chromium tag and Vivaldi major/minor
series; the last component matches the versioned library filename.

```sh
mise run pkg:update --verbose vivaldi-ffmpeg
bash packages/vivaldi-ffmpeg/update-ffmpeg-ref.sh --latest
mise run pkg:build vivaldi-ffmpeg
```

The synchronized updater tracks Arch's browser/codec packages and the
upstream FFmpeg 8.1 maintenance series independently of system FFmpeg.
The Arch Chromium patch stays pinned to its original packaging tag
across FFmpeg point releases; the build must successfully apply that patch.
Both Chromium and Vivaldi codec recipes use the same maintenance policy.
Run their existing updater entrypoints in the checkout. Both use the shared
resolver at `.mise/lib/pkg/codec.py` through isolated distro Python.
The updater refuses mismatched browser/codec series, component downgrades,
and FFmpeg major/minor series changes pending an ABI and patch review. If
publication is interrupted, inspect the reported recovery copies before retrying. Test playback after installing
the built package and restarting Vivaldi. The original source pins are not
changed merely by switching to the new package-version format.

### Maintain the published repository

Preview potentially destructive changes first:

```sh
mise run repo:update --dry-run
mise run repo:clean --dry-run
mise run repo:prune --dry-run
```

- `repo:update` indexes the newest matching package archives.
- `repo:clean` removes database entries no longer produced by a recipe in `packages/`.
- `repo:prune` removes unindexed archives and older versions (retaining two versions per indexed package by default).

Run each task again without `--dry-run` to apply it. `mise run repo:maintain` performs update, database reconciliation, pruning, and a host pacman sync refresh in sequence; it **does modify and remove published data**. The published repository is persistent and has no `repo:destroy` task.

Run packaging mutations through `mise run` as the same maintenance user, using the same mise state directory. A shared task lock serializes builds, recipe changes, chroot operations, and repository maintenance across terminals and worktrees for that user. `repo:maintain` holds the lock across its full sequence. Direct scripts (including the codec updaters), manual pacman or repo commands, and other users or hosts do not share the lock. Do not run them against the same state while a packaging task is active.

If a forced import or recipe update reports a retained recovery copy, stop other packaging tasks and inspect the reported path before retrying. Restore the original recipe directory or the matching `PKGBUILD` and `.SRCINFO` before building. Review newly imported recipes and updater configuration before running tooling that evaluates them. `makepkg --printsrcinfo` evaluates recipe code, and `nvchecker` configuration can invoke external programs.

For chroot maintenance, use `mise run chroot:update` to provision/update it. `mise run chroot:destroy` removes **only** the configured disposable build chroot, not the published repository.

Run `mise tasks` to see the full command list, including `aur:import` and `check-installed`.
`check-installed` is read-only and uses the toolkit's explicitly provisioned
[Python environment](docs/packaging-toolkit-roadmap.md#phase-2-handoff--native-python-environment).
It does not provision Python or fall back to Bash. Use `--strict` to fail on
skipped or unknown checks. `pkg:select-installed`, `pkg:clean`,
`repo:config`, and `aur:import` use the system Python standard library
and work before `py:sync`.
Selection first takes recipes with a unique qualifying output. It then checks
shared outputs in filesystem-byte order, preferring an exact directory name
among actual providers. The saved list follows recipe traversal order.

## Use the toolkit from another repository

Pin an exact toolkit Git commit and include only its task directory. Keep your
recipes, selection, repository paths, chroot, and resource lock in your own
mise configuration. Keep the locked Python environment in the toolkit
checkout. See the [consumer configuration and qualification guide](docs/phase9-consumer-compatibility.md).

## Tests and contributions

Tests run at two levels. From the repository root:

```sh
mise run test       # Shared Bats tooling tests
mise run test:all   # Shared tests, then package contracts and regressions
mise run lint:shell # Opt-in ShellCheck for Bash helpers and mise task scripts
```

The shared `test` task runs `test:install-libs` before Bats, and `test:all`
runs that same shared task. The installer fetches the pinned `bats-support`,
`bats-assert`, and `bats-file` into the ignored `.mise/vendor/bats/` directory
on first use. For direct Bats runs that load these libraries, run
`mise run test:install-libs` first and use the configured `BATS_LIB_PATH`.

To run only package-level checks:

```sh
cd packages
mise run test       # Package contracts and specialized regressions
```

The package-level tasks are inherited in package subdirectories; they still run the full package test group. [GitHub Actions](.github/workflows/tests.yml) runs the shared tests and package-level tests in separate jobs. Most tests use fixtures and mocked external tools; **passing CI is not a substitute for an actual package build**.

When contributing a recipe or making a packaging change:

1. Edit or add `packages/<name>/PKGBUILD` and its generated `.SRCINFO`. Add `.nvchecker.toml` when upstream update checks are supported.
2. On an Arch host with `makepkg`, verify metadata with `bash tests/check-srcinfo.sh packages/<name>` (replace `<name>` with the actual directory).
3. Run `mise run test:all`. For wrappers, custom update scripts, or install hooks, add the relevant contract registration and focused regression tests described in the [package contract guide](tests/contracts/README.md).
4. Open a [pull request](https://github.com/OpenArsenal/Packages/pulls) with the change and any relevant build/test notes.

Report packaging or tooling problems in [GitHub Issues](https://github.com/OpenArsenal/Packages/issues).

## Scope and licensing

This repository supplies **packaging sources and local maintenance tools**. It does not publish a binary repository through GitHub Actions; published artifacts are managed at the configured local filesystem path. Building and maintenance operations assume a trusted Arch/CachyOS packaging environment.

There is currently **no top-level repository license file**. Individual `PKGBUILD` `license` declarations describe the packaged upstream software and should not be taken as a license for this repository's own files.
