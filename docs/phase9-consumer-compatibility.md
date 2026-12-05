# Phase 9 review — Bash retirement and pinned consumer compatibility

**Decision requested.** Keep using a pinned checkout of this repository. Approve only the narrow setup and installed-selection changes below after reviewing the frozen evidence. Do not extract or publish a shared toolkit in this phase. No production code is changed at this checkpoint.

## Fetched baseline

| Ref at start | Exact commit | Phase 8 merge `c3aa8df3` | Empty-URL fix `d2523add` |
| --- | --- | --- | --- |
| Local `main` | `d2523add2713d53943d205261116f902b06dd1e4` | Yes | Yes |
| Fetched `origin/main` | `fedc7d3085381ec2125f172e9935506eec2d693c` | Yes | No |

`git rev-list --left-right --count main...origin/main` returned `1  0`. The sole local-only commit is `fix(packaging): accept empty URLs in pacman package descriptors`, with a verified maintainer SSH signature. It changes the native probe and adds local/sync descriptor tests. The clean worktree allowed creation of `refactor/toolkit-consumer-compatibility` from local `main`. No existing commits, refs other than the fetch and new branch, or package changes were reconciled. The exact pin is available in this local clone, not from the fetched remote alone.

## Live caller inventory

All 22 live executable file tasks under `.mise/tasks` dispatch through isolated distro Python. `repo:maintain` is one additional task defined in TOML. The task files locate their imports using the defining file, not cwd.

| Public or nested entrypoint | Live implementation and subprocess boundary |
| --- | --- |
| `doctor`, `doctor --python`, `py:sync/lint/fmt/test` | `packaging_env` checks PATH or probes the toolkit venv under a checkout-directory lease. Python doctor reads effective host settings via absolute `/usr/bin/pacman-conf`. Sync calls `mise -C <toolkit> which uv`, then that pinned uv against the toolkit project and lock with distro CPython. Dev tools execute from the toolkit's venv and cwd. |
| `pkg:plan/build/build-selected` | `pkg/build_task` reads selection via `request_file`, validates configuration, then `package_worker` enters `pkg/build`. `planner_cli` uses the pure `planner_core`, `catalog`, and `repo/records`. Archive reads use bsdtar, missing metadata uses makepkg, and host facts use `pacman-conf`, pyalpm, and when required `native_trust` through GnuPG, sqlite3 and setpriv. Build calls nested `mise run repo:create` and `chroot:create` after a complete plan, then makechrootpkg, `repo/publication`, `chroot.enable_repo` and `repo.host.refresh`. Native tools still source package recipes or distro helpers where applicable. |
| `pkg:update` / `update` | `package_worker → pkg/update → catalog, request_file, staging, native_probe, native_trust, repo/records`. Calls pkgctl, makepkg, Git, coreutils, bsdtar and the private read-only unshare/mount/setpriv/pacman chain. The codec branch prints a package-local Bash command for manual action. It doesn't execute that wrapper. |
| `pkg:select-installed`, `check-installed`, `pkg:clean` / `clean` | `installed_selection` calls pacman and pacman-conf, plus makepkg when recipe metadata is absent, then uses a Python atomic selection-file write. `check-installed` enters the toolkit venv and `installed_check` calls pacman and timeout/nvchecker. It is OpenArsenal policy and excluded in the example consumer. `pkg/clean` walks and removes log directories in Python. |
| `aur:import` | Distro Python `aur/import_recipe` calls Git and exact-target coreutils operations for staged import and recovery. It checks for a regular PKGBUILD without sourcing it. |
| `repo:config/create/refresh-sync` | Distro Python `repo/config` and `repo/host`. Config formats only. Create uses id/install (sudo if needed). Refresh resolves effective host DBPath with pacman-conf, removes only named cache entries and invokes pacman through the privilege boundary. |
| `repo:update/clean/prune`, `repo:maintain` | Leased `repo/publication`, `repo/reconcile`, and `repo/prune`/ `prune_capture`, sharing records, archive checks and native adapters. Native calls include bsdtar, pacman -Qp, makepkg, sort, repo-add/remove and paccache. Mise holds one resource lock over four nested commands in `maintain.toml`. |
| `chroot:create/update/destroy` | Distro Python `chroot` shares `repo.host.root_command`. Calls findmnt, mkdir, mktemp, pacman-conf, pacman, mkarchroot, install, arch-nspawn and confined rm where applicable. Update depends on create, and destroy retains mise confirmation. |

| Remaining shell surface | Caller and disposition |
| --- | --- |
| `.mise/lib/install-bats-libs.sh` | The only tracked toolkit-owned Bash file outside package/test trees. It pins three Bats libraries, checks version markers and `load.bash`, and replaces staged vendor installs. `test:install-libs` and the repository-level `postinstall` hook both call it. A fresh **uv-only** install in disposable mise state ran the hook and fetched all three libraries. **Retain** the explicit test installer. **Remove** its automatic production setup caller after adding explicit test setup in both Bats CI jobs and updating the README. |
| `repo:maintain` and repository-only `SOURCE_DATE_EPOCH` | The TOML task delegates to four `mise run` commands through mise's default inline shell (observed `sh -o errexit -c`). The repository config's template evaluates a Git/date command. **Retain** both. Neither sources a toolkit Bash implementation. The consumer does not load OpenArsenal's timestamp template, defaults, hook or test tasks. |
| `doctor`'s Bash availability check, native tools | **Retain**. On CachyOS, makepkg, pkgctl, mkarchroot, makechrootpkg, arch-nspawn, paccache and updpkgsums are Bash programs supplied by the distro, not by the toolkit. Downstream PKGBUILDs remain shell inputs to the native tools. This is not a claim that Arch packaging runs without Bash. |
| Package-local codec wrappers | **Retain outside migration**. The Chromium and Vivaldi `update-ffmpeg-ref.sh` wrappers resolve `../../.mise/lib/pkg/codec.py` from their own directories and exec distro Python. `pkg:update --apply` prints the package-local command on out-of-date results. `codec.py` builds a Bash argv only for a diagnostic exception, not another invocation. The copied package wrapper is not a generic consumer template. |
| Test-only shell | **Retain**. `lint:shell`, `tests/toolkit-shell-files.sh`, `tests/check-srcinfo.sh`, Bats and its sourced vendor and test helpers, CI shell snippets, and frozen Bash copies are test or development entrypoints. No production sourcer or runtime fallback for the removed `task.sh`, `python-env.sh`, repo or planner helper trees, or private build publication bridge was found. |

## Consumer contract and replay

The [example mise config](../tests/fixtures/phase9-consumer/mise.toml) includes only the sibling pinned checkout's task directory. It gives the consumer its own recipes (with spaces in the path), selected file, `satellite` repository, archive and index paths, signature statement and chroot root. This is a separate Git working tree with recipes in its own index, not an OpenArsenal worktree. The fixture uses private HOME, mise state/config/cache/data, a consumer `.venv` with a nonworking interpreter, and a poison consumer `PYTHONPATH`. It does not require a consumer Python project or an installation into one.

| Path or concern | Owner and evidence |
| --- | --- |
| `PKGBUILDS_ROOT`, `PACKAGES_DIR`, selection, repository, chroot | Consumer config root. The no-venv stanza and already-provisioned chroot tasks print consumer paths. Selection write and report use the consumer file. Archive preview sees only consumer paths. |
| Invocation cwd | `pkg:plan .` from a recipe directory identifies that recipe. Root `pkg:plan` reads the saved list. The package subdirectory prune still invokes paccache from the consumer root. The build task has the same invocation-cwd metadata as plan, while build-selected reads the saved list from config scope. |
| Source, lockfile and Python environment | Toolkit. The fixture pins and checks HEAD, uses the unchanged uv lock and runs the real ready environment even with a poisoned consumer Python environment. Missing/stale tests use another clone of the same pin. The native Python environment lease is on the physical checkout directory and is distinct from the mise package lock. |
| Effective host database | The host's pacman config in production, a disposable `pacman.conf` and DBPath in the fixture. Neither `REPO_DB` (published index) nor `CHROOT_PACMAN_CONF` controls host reads or refresh. The fixture runs actual pacman read operations through a restricted wrapper, native pyalpm, and the read-only namespace probe. Simulated operations are pkgctl/makepkg update input, repo-add/remove writes, the paccache retention response and the last pacman sync. No host databases, chroots, configs or trust stores are touched. |
| Shared resource | Owner and waiter run under the same maintenance UID, `MISE_STATE_DIR`, and lock name, referencing the same resource through a symlink alias. Waiter reaches mise's lock wait while the final refresh child is paused and logs no inspection. The disjoint consumer with a separate lock and private host DB progresses before release. These locks do not protect direct commands, other lock domains, or incompatible settings aimed at one resource. |

Reproduce from the review branch on supported x86-64 Arch/CachyOS as a non-root user with native tools and unprivileged user/mount namespaces. This reproduction needs network for the locked provisioning step and stays offline for the replay. Keep the fixture root free of spaces for the pacman config while recipe paths intentionally include them.

```sh
phase9_fixture=$(mktemp -d /tmp/openarsenal-phase9.XXXXXXXX)
git clone --no-local --no-checkout "$PWD" "$phase9_fixture/toolkit"
git -C "$phase9_fixture/toolkit" switch --detach d2523add2713d53943d205261116f902b06dd1e4
(
  cd "$phase9_fixture/toolkit"
  export MISE_STATE_DIR="$phase9_fixture/setup-state"
  export MISE_CACHE_DIR="$phase9_fixture/setup-cache"
  export MISE_CONFIG_DIR="$phase9_fixture/setup-config"
  export MISE_DATA_DIR="$phase9_fixture/setup-data"
  export MISE_TRUSTED_CONFIG_PATHS="$phase9_fixture"
  mise install aqua:astral-sh/uv
  mise run --skip-tools py:sync --dev
)
/usr/bin/python3 -IB tests/fixtures/phase9-consumer/replay.py "$phase9_fixture"
```

The explicit install at this pin also fetches test libraries into that ignored, disposable checkout. Use a fresh fixture directory for every replay. To use an already downloaded minimum mise binary, set `PHASE9_MISE=/absolute/path/to/mise` for the replay. The script puts that binary's directory on PATH for nested mise calls too. Both mise **2026.12.3** and **2026.11.14** passed all 22 replay cases (including five expected refusals) on CachyOS with distro Python 3.14.10, uv 0.13.10, pyalpm 0.12.0 and libalpm 16.0.1. The two runs match on argv, cwd, status and stdout apart from the version banner. Task-command banners and lock timing on stderr can vary. The focused existing empty-URL and inspection-error suite passed 10 tests. The explicit Bats task reused the three installed tags (support 0.3.0, assert 2.2.4, file 0.4.0) and the library-discovery Bats smoke test passed.

In the disposable pinned clone on tmpfs, the existing native suite passed all 502 Python tests. The full shared/package test run passed 72 shared Bats, 16 package Bats and 8 contract unit tests, and checked 153 recipes, 166 local checksums, 22 install hooks and 33 launchers. ShellCheck passed. The initial restricted runner could not resolve the locked source download and added delays to nested task completion. Provisioning and qualification succeeded on retry with network access for setup and normal process handling for the replay, still using only disposable packaging state.

See the observations for [current mise](../tests/fixtures/phase9-consumer/observations.json) and [minimum mise](../tests/fixtures/phase9-consumer/observations-minimum.json), plus the [native call trace](../tests/fixtures/phase9-consumer/calls.jsonl) for shared-resource calls and lock-stage order. Disposable paths and lock timing are normalized.

## Findings, cutover gates and rollback

1. **Fix installed selection's empty-URL rejection.** The native probe fix is deliberately narrow. `installed_selection.complete()` still rejects a valid local record with an empty optional `%URL%` before it can compare Packager values. The replay preserves the selection on this failure. Mirror the URL-only exception locally without sharing or moving the broader descriptor parsers. Test the same selection both preview and apply, an empty required Name/Version/Packager, duplicate required fields, and a failed native query. The latter cases must still fail before replacing the selection.
2. **Make Bats provisioning explicit.** Delete the global postinstall hook, keep the existing test task, and add one explicit setup step in each Bats CI job after mise installs the tools. Update local setup instructions. Acceptance is a fresh pinned uv-only install without Bats clones or vendor creation, plus two explicit Bats installs demonstrating the pins and idempotence and the shared/package Bats suites. Do not port the helper or remove Bash from doctor.
3. **Document the pinned-inclusion contract.** Keep the example as a reference with the exact signed Git pin, not a floating remote path. Preserve lock name, maintenance UID and state directory when sharing any state, including the effective host DB. Keep data out of the toolkit clone and keep the venv out of Git. Qualify the same config on minimum mise and with the current release. Require the no-write previews, dependency order and no-work build, readiness refusal, installed selection and lock barrier. Keep the existing functional core and imperative shell design, Toolz, pyalpm, and mise-managed uv. There is no new abstraction or runtime dependency needed.

The `ollama-cuda12` regression uses the pinned recipe copied into the consumer, with a simulated upstream bump to `0.40.20`. The real probe checks valid local and sync descriptors containing empty URLs, sees `ollama=0.40.20` is unavailable, and defers with status 0. Removing the local DB marker forces status 1 without a deferral. The recipe tree and DB are unchanged in both cases. The second requested recipe is never entered after the inspection failure. Never treat unknown availability as a miss.

After review, use independent signed commits for the two production changes, with tests in the same commit as each change. Revert the setup change together with its CI/docs changes if test setup regresses. Revert the installed-selection change independently if provenance behavior differs, and inspect or restore any already-saved selection separately. To roll back a consumer pin, stop cooperating writers, point its include at the previous **qualified** checkout, provision or verify that checkout's own environment, validate tasks, and run previews before resuming. Do not roll below the empty-URL probe fix on hosts with those descriptors. A Git revert does not restore archives, indexes, chroots or host cache. Follow the [Phase 8 rollback guide](phase8-build-chroot.md) and [prune recovery guide](phase7-prune-recovery.md) for external writes.

Ponytail Review verdict is to approve the narrow cutover only after its gates, not distribution. Fresh real devtools builds, signatures for a deployed second repository, deployment-filesystem recovery and distribution rights remain separate qualification work. Nothing in this checkpoint authorizes a push, PR, merge, release or shared toolkit repository.
