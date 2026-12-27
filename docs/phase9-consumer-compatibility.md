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

Each [replay](../tests/fixtures/phase9-consumer/replay.py) writes `observations.json` and `calls.jsonl` in its disposable fixture root. Run each mise version in a fresh directory to compare results. The [original qualification logs](https://github.com/OpenArsenal/Packages/tree/34258277e9a2c249e832bccb6e8817229346b938/tests/fixtures/phase9-consumer) preserve both versions' observations and the shared-resource call order.

## Findings, cutover gates and rollback

1. **Fix installed selection's empty-URL rejection.** The native probe fix is deliberately narrow. `installed_selection.complete()` still rejects a valid local record with an empty optional `%URL%` before it can compare Packager values. The replay preserves the selection on this failure. Mirror the URL-only exception locally without sharing or moving the broader descriptor parsers. Test the same selection both preview and apply, an empty required Name/Version/Packager, duplicate required fields, and a failed native query. The latter cases must still fail before replacing the selection.
2. **Make Bats provisioning explicit.** Delete the global postinstall hook, keep the existing test task, and add one explicit setup step in each Bats CI job after mise installs the tools. Update local setup instructions. Acceptance is a fresh pinned uv-only install without Bats clones or vendor creation, plus two explicit Bats installs demonstrating the pins and idempotence and the shared/package Bats suites. Do not port the helper or remove Bash from doctor.
3. **Document the pinned-inclusion contract.** Keep the example as a reference with the exact signed Git pin, not a floating remote path. Preserve lock name, maintenance UID and state directory when sharing any state, including the effective host DB. Keep data out of the toolkit clone and keep the venv out of Git. Qualify the same config on minimum mise and with the current release. Require the no-write previews, dependency order and no-work build, readiness refusal, installed selection and lock barrier. Keep the existing functional core and imperative shell design, Toolz, pyalpm, and mise-managed uv. There is no new abstraction or runtime dependency needed.

The current replay generates a disposable `fixture-client` recipe in the consumer. A simulated update requires `fixture-runtime=2`. The real probe checks valid local and sync descriptors containing empty URLs, sees that the exact dependency is unavailable, and defers with status 0. Removing the local DB marker forces status 1 without a deferral. The recipe tree and DB are unchanged in both cases. The second requested recipe is never entered after the inspection failure. Never treat unknown availability as a miss.

After review, use independent signed commits for the two production changes, with tests in the same commit as each change. Revert the setup change together with its CI/docs changes if test setup regresses. Revert the installed-selection change independently if provenance behavior differs, and inspect or restore any already-saved selection separately. To roll back a consumer pin, stop cooperating writers, point its include at the previous **qualified** checkout, provision or verify that checkout's own environment, validate tasks, and run previews before resuming. Do not roll below the empty-URL probe fix on hosts with those descriptors. A Git revert does not restore archives, indexes, chroots or host cache. Follow the [Phase 8 rollback guide](phase8-build-chroot.md) and [prune recovery guide](phase7-prune-recovery.md) for external writes.

Ponytail Review verdict is to approve the narrow cutover only after its gates, not distribution. Fresh real devtools builds, signatures for a deployed second repository, deployment-filesystem recovery and distribution rights remain separate qualification work. Nothing in this checkpoint authorizes a push, PR, merge, release or shared toolkit repository.

## Approved cutover and signed qualification

The pre-cutover observations above remain frozen at `d2523add`. The approved implementation was tested at **`256bf1530051ea657f3bdb546c6532bedd0c60cd`**, with its SSH signature verified. It includes `c56ef866` (explicit Bats setup) and inherits `d2523add` (the local-only native probe fix). The reference and documentation commits after that pin do not change the tested runtime tree.

- A fresh mise data directory installed only uv 0.13.10 and provisioned the locked Python environment without creating `.mise/vendor/bats`. Installing Bats and ShellCheck still did not create it. The normal `mise run test:all` then provisioned the three pinned libraries via the shared `test` dependency. The Bats job in CI uses that same entrypoint. Package-only regressions and the targeted shared unit/integration tasks do not load the vendor libraries, so they do not get a new network prerequisite.
- Installed selection now accepts only this one exception to the nonempty-stanza check. It still rejects a missing, empty, wrong, or duplicated required identity/Packager field, or an unrelated truncated stanza. The real pacman test checks preview preserves the original bytes and mode 0640, apply atomically replaces the list in mode 0600, and malformed input preserves both the original bytes and mode in preview and apply. The pinned consumer replay uses the same empty-URL descriptor as the pre-cutover reference.
- The consumer replay passed 22 cases on mise 2026.11.14 and 2026.12.3, now with four expected refusals per run. Both `ollama-cuda12` cases still gate the update. Staging the newer recipe with an unavailable dependency exited 0 with a deferral, and deleting the disposable DB marker exited 1 without starting the next recipe.
- The guarded clean-checkout run passed 72 shared and 16 package Bats tests, 8 Python package-contract unit tests, and the checks of 153 recipes, 166 source checksums, 22 install-hook references and 33 launchers. The host-command guard was not reached. ShellCheck, Bash syntax, workflow stdlib-Python syntax, actionlint, and mise task validation at root and package scope passed. The two mise versions validated 30 root and 32 package-scope definitions.

### Offline native suite and complete-diff review

Both distributions passed **504 native Python tests**, Ruff lint and Ruff format on the signed pin. Arch used `archlinux/archlinux@sha256:b7bc5f08ba48a6387964fa4de01641766c8fe10d72b1afbe12517de6c0c590d8` with CPython 3.14.10-1 and pacman 7.1.0.r9.g54d9411-4. CachyOS used `cachyos/cachyos-v3@sha256:9ff462b468c462138a3af9c19e214916b9e7b6cc5dbf2752cde4cc6e27df84e2` with CPython 3.14.10-3 and pacman 7.1.0.r9.g54d9411-6. Both used the unchanged `uv.lock` (SHA-256 `e7615a056b085c4d2db66447ab7a126e01dfa1b165a727f47b86bcb4410eff3b`).

Export the provisioned guest root, omitting device nodes, with the prepared checkout at `/work/toolkit` and its environment at the installed path. Use the CI namespace shape, with native test scratch on tmpfs:

```sh
env -i PATH=/usr/bin:/bin bwrap --unshare-all --unshare-user --new-session \
  --die-with-parent --cap-drop ALL --ro-bind "$rootfs" / \
  --bind "$rootfs/work" /work --bind "$rootfs/home/toolkit" /home/toolkit \
  --dev /dev --proc /proc --tmpfs /run --tmpfs /tmp --chdir /work/toolkit \
  --setenv HOME /home/toolkit --setenv MISE_OFFLINE true \
  --setenv MISE_TRUSTED_CONFIG_PATHS /work /usr/bin/bash -euc '
    mise run --skip-tools py:lint
    mise run --skip-tools py:fmt --check
    mise run --skip-tools py:test
  '
```

A Docker-only unprivileged runner denied the probe's nested `/proc` mount. Both distros failed the ten namespace-dependent tests there, and the updater correctly refused to treat that inspection error as a miss. The offline namespace runs passed those cases without changing the probe or lowering its guards.

Ponytail Review compared the complete branch with fetched `origin/main` at `fedc7d3085381ec2125f172e9935506eec2d693c`. No blocking change was found for pinned inclusion. The two URL exceptions are narrow and scoped to different parser contracts. The inherited `d2523add` probe still rejects incomplete required fields, duplicate keys, unsafe filenames, and inspection errors. The installed-selection change leaves traversal and the atomic writer untouched. The Bats change disconnects uv setup from test downloads without adding a runtime path or new dependency. Package trees, the Python dependency graph, and the lock and trust adapters are unchanged.

### Real Arch build with independent Git and pacman state

The [real-build fixture](../tests/fixtures/phase9-consumer/qualify-build.sh) uses real mise, devtools, libalpm, makepkg, repo-add and pacman. Root privileges are confined to a dedicated Arch systemd container with no host binds. It initializes the guest's distro keyring, keeps required trusted distro package signatures, and redirects only the disposable guest's default pacman configuration to the consumer. The fixture repository uses unsigned test archives. Their package code is generated in a separate Git working tree. The consumer recipe copies data from a file installed by its dependency, so it cannot finish if that dependency isn't really installed.

Root `mise run --skip-tools pkg:plan` ordered `phase9-dependency` before `phase9-consumer`. From `recipes/phase9-consumer`, `mise run --skip-tools pkg:build` created the real chroot, built and published the dependency, installed it, then built and published the consumer. The fixture verified both `%FILENAME%` entries against native archive queries and read the dependency's payload from the consumer archive. Replanning produced no work.

The guest's `pacman-conf DBPath` resolved to `/work/consumer/host-db`, and `pacman -Sl satellite` listed both packages at `1-1`. Exactly one `pacman -Sy --noconfirm` was logged in the consumer's log after both publications. The private sync DB matched the published index byte-for-byte, the unrelated sync sentinel survived, and checksums of the default guest sync DBs were unchanged. No production repositories, chroots, or sync databases were mounted.

| Verified output | SHA-256 from this run |
| --- | --- |
| `phase9-dependency-1-1-any.pkg.tar.zst` | `ea039ed130437af0e2decd39cbf9036b215a2843bfa1bcd2340c41d59b88442f` |
| `phase9-consumer-1-1-any.pkg.tar.zst` | `b797f0a95ee8b816f28eea86ad5cfd5d5c592ac4e1a53ad6a5aea98d9d6e9d05` |
| Published index and refreshed `host-db/sync/satellite.db` | `60225b67cf15b1c0d308721a681ebcd5e8990c1f9168822e5dac459d1d81f43c` |

Reproduce from the review branch. Use a fresh disposable guest and never mount a host pacman directory or the checkout into it. The commands use the pinned Arch image, an executable temporary filesystem for uv builds, and a guest-local 1024-task limit to avoid the PID pressure seen in Phase 8. The real build also used `btrfs-progs` because the guest's backing filesystem was Btrfs.

```sh
pin=256bf1530051ea657f3bdb546c6532bedd0c60cd
git verify-commit "$pin"
fixture_dir=$(mktemp -d /tmp/openarsenal-phase9-build.XXXXXXXX)
git bundle create "$fixture_dir/toolkit.bundle" refactor/toolkit-consumer-compatibility
guest=openarsenal-phase9-replay
image=docker.io/archlinux/archlinux@sha256:b7bc5f08ba48a6387964fa4de01641766c8fe10d72b1afbe12517de6c0c590d8
docker run -d --name "$guest" --pids-limit 2048 --privileged --cgroupns private \
  --tmpfs /run --tmpfs /tmp:exec,mode=1777 "$image" /sbin/init
# After the guest's /run/systemd/private socket is ready:
docker exec "$guest" systemctl set-property --runtime init.scope TasksMax=1024
docker exec "$guest" pacman -Syu --noconfirm --needed \
  base-devel git python mise ninja jq pacman-contrib devtools btrfs-progs
docker exec "$guest" bash -euc '
  useradd --uid 60001 --create-home toolkit
  install -d -o toolkit -g toolkit /work
  touch /work/.phase9-disposable
'
docker exec -i "$guest" bash -euc 'cat > /work/toolkit.bundle' < "$fixture_dir/toolkit.bundle"
docker exec -u toolkit "$guest" git clone --branch refactor/toolkit-consumer-compatibility \
  /work/toolkit.bundle /work/toolkit
docker exec -u toolkit "$guest" git -C /work/toolkit switch --detach "$pin"
docker exec -u toolkit -w /work/toolkit "$guest" bash -euc '
  mise trust .mise/config.toml
  mise install aqua:astral-sh/uv
  test ! -e .mise/vendor/bats
  mise run --skip-tools py:sync --dev
  test ! -e .mise/vendor/bats
'
docker exec -i "$guest" bash -xs -- "$pin" \
  < tests/fixtures/phase9-consumer/qualify-build.sh
docker rm -f "$guest"
```

For the 22-case replay, use the signed pin in the earlier clone command, and pass `"$pin"` as the second argument to `replay.py`. The pre-cutover pin remains the default for historical replay.

### Rollback and scope

Keep pinned inclusion in this repository. Do not create or publish a separate toolkit repository. For a code rollback, revert the installed-selection change and its regression in one signed revert if needed. Revert the Bats setup change together with its docs and CI wiring if needed. Neither requires reverting `d2523add`. A consumer can stop writers and switch to the audited `d2523add` pin, then validate the included tasks and the toolkit-owned environment before previewing operations. The old pin restores the optional-URL selection refusal and the Bats install hook. Do not point an active consumer at `origin/main` while that ref still lacks the native empty-URL fix.

Discard disposable test state rather than restoring it. In a deployed consumer, reverting code does not undo selection writes or a partial publication. Restore the selection file separately if needed. Restore matching archives, signatures and both indexes together under the cooperating resource lock before refreshing the consumer's configured sync database. The real build qualifies an unsigned test repository on Arch, not the signing policy of a deployed second repository. Native devtools lifecycle qualification for CachyOS remains outside this second-consumer run.
