# Packaging toolkit roadmap

## Handoff

Phase 0 is complete. [PR #71](https://github.com/OpenArsenal/Packages/pull/71) landed on `main` at `55f28624ea829584b9b9c4840deae982e1a88934`. Git range comparison matched all 12 approved patches and the merged tree was identical to the reviewed safety branch. [Post-merge GitHub Actions](https://github.com/OpenArsenal/Packages/actions/runs/46528688572) passed. The minimum supported mise version is **2026.11.14**.

In an isolated checkout of the merged commit, `mise run test:all` passed 66 shared Bats tests, 16 package Bats tests, and 8 Python unit tests. Contracts checked 153 recipes, 166 local checksums, 22 install-hook references, and 33 launchers. Bash syntax, ShellCheck, and mise task validation at both scopes passed.

`refactor/packaging-toolkit` started from that baseline at `c763a0a0`, with this roadmap as its only follow-up. Keep `main` as the safety baseline until the Phase 1 review. Use Sequential Thinking to challenge trade-offs and Ponytail Audit, Ponytail, and Ponytail Review to keep and review the smallest complete change.

## Phase 1 handoff

Phase 1 keeps the existing Bash behavior reference and native Arch operations. It
does not add a Python runtime, change dependency resolution, or distribute the
toolkit. The two in-tree codec entrypoints use one Bash resolver for explicit
versions and still dispatch `--latest` to the existing staged two-file update.
They require the shared helper in the checkout. The build tasks share planning,
the no-work check, nested repository and chroot setup, and plan execution.
Selection and its failure behavior stay with each task. Setup is not a static
mise dependency because it must not run before a complete nonempty plan.

The implementation commits are `9bcf1651` (codec resolver), `a669da82` (guarded
build orchestration), and `3f28578f` (consumer paths and native locking).
`af1bd362` corrects the consumer regression to check stdout and stderr separately.

### Local consumer contract

Load the toolkit task directory, not the toolkit's project config. Helpers use
their defining files to find code. The consumer's configuration supplies recipe
paths, package selection, signature policy, and resource locations. `pkg:plan` and
`pkg:build` retain their invocation-directory behavior. Other tasks run in their
existing config scope, including `packages/mise.toml` for package tests.

```toml
min_version = "2026.11.14"

[task_config]
includes = ["/path/to/toolkit/.mise/tasks"]
excludes = ["/path/to/toolkit/.mise/tasks/check-installed"]

[vars]
packaging_state_lock = "consumer-packaging-state"

[env]
PKGBUILDS_ROOT = "{{ config_root }}"
PACKAGES_DIR = "{{ config_root }}/recipes"
PACKAGES_FILE = "{{ config_root }}/requested.txt"
REPO_NAME = "consumer"
REPO_BASE = "/path/to/consumer/resources"
REPO_DIR = "{{ env.REPO_BASE }}/archives"
REPO_DB = "{{ env.REPO_DIR }}/consumer.db.tar.zst"
REPO_SIG_LEVEL = "Required TrustedOnly"
CHROOT_BASE = "{{ env.REPO_BASE }}"
CHROOT_DIR = "{{ env.CHROOT_BASE }}/build-root"
```

Use absolute resource destinations and choose the signature policy for that
repository. The paths above are examples, not provisioned defaults. Run
`mise tasks validate` from the consumer checkout before using its tasks. Include the
consumer's own task directory explicitly if needed, after the toolkit entry so
local definitions win. The consumer owns its tools, test hooks, local environment
overrides, packager, and reproducibility settings. OpenArsenal retains its
existing defaults in `.mise/config.toml` and `.env.example`. Recipe codec policy,
the installed checker with its recipe-specific exception, test wiring, and CI
remain local. The live build still writes archives to `REPO_DIR` and logs next to
the recipe, and a configured `REPO_BASE` may be bound into the chroot.
`CHROOT_PACMAN_CONF` affects chroot provisioning, not the host sync database.

### Locking and remaining limits

Set `vars.packaging_state_lock` consistently at every scope that uses the shared
tasks. Missing and invalid names fail during native mise task resolution.
OpenArsenal still uses `openarsenal-packaging-state`. The same lock is held
during planning and publication and across all four `repo:maintain` stages.
Task names and Git checkout names are not resource identities. Consumers that
overlap in recipes, selections, logs, archive destinations, chroots, or the
effective host pacman database need the same name, maintenance user, and
`MISE_STATE_DIR`. Account for symlink aliases and for `pacman -Sy` acting on the
configured host database even when repo names differ. Use separate resources
for independent operation. One lock does not make incompatible chroot or repo
configurations safe to share, and it does not cover direct scripts, manual
native tools, other users, or other hosts.

The consumer fixture exercises the shared file tasks and the native TOML
maintenance chain without copying either. Its native Arch commands are mocked,
so it does not prove real builds, package signatures, or host behavior. Remote
task distribution and extraction remain separate decisions. See the remaining
limits below for external-state recovery.

### Phase 1 validation

- The guarded full suite passed from a clean checkout of signed commit
  `af1bd362`. It passed 68 shared Bats tests, 16
  package Bats tests, and 8 Python tests. Contracts checked 153 recipes, 166
  local checksums, 22 install-hook references, and 33 launchers.
- Bash syntax, ShellCheck, and mise task validation at both scopes passed on
  mise `2026.11.14`. The host-command guard was not reached. Public task
  definitions matched the baseline at the root, under `packages/`, and from a
  recipe directory.
- The consumer tests verify independent paths and signature policy, failure
  on missing or invalid native locks, shared-resource serialization across
  the maintenance chain, and progress on disjoint resources. Ponytail Review
  confirmed the Bash planner is unchanged and provisioning still follows a
  complete plan.
- Git verified the SSH signatures on the three implementation commits and the
  test correction. Phase 1 is ready for review. Phase 2 is not started.

### Phase 2 prerequisites at the Phase 1 handoff

- Establish the Python environment before the planner migration. Retain
  Bash behavior, diagnostics, provider precedence, and fixture outputs
  as the parity baseline.
- Verify mise-managed uv and a locked environment on Arch and CachyOS, including
  system interpreter and libalpm compatibility, effective config reads through
  `pacman-conf`, pyalpm imports and comparisons, and isolated read-only fixtures.
  Review pyalpm's GPL terms before distribution or extraction.
- Preserve the native build and publication shell, after-plan setup order,
  confirmed lock boundaries, and no-write previews when switching the planner.

## Phase 2 handoff — Native Python environment

Phase 2 is infrastructure only. The Bash planner, provider precedence,
package contracts, native builds, signing, chroot operations, publication,
and existing packaging locks are unchanged. Phase 3 is the proposed
planner migration and needs separate approval.

### Ownership and setup

- The toolkit checkout owns the source, root `pyproject.toml`, `uv.lock`,
  and its ignored `.venv`. mise pins uv `0.13.10` through the aqua backend.
  uv owns Toolz (including `toolz.curried`), the pyalpm source build, and
  the optional `dev` group with pytest, Hypothesis, and Ruff. Build
  isolation stays on. The lock records the source archive hash and the
  Python graph, and `pyproject.toml` constrains the Python build tools.
- The distro owns `/usr/bin/python`, libalpm, its headers and pkg-config
  metadata, the C toolchain, Ninja, `pacman-conf`, and `vercmp`. The
  supported target is x86-64 Linux with distro CPython **3.14**, not a
  downloaded interpreter. On Arch and CachyOS, the relevant packages
  include `python`, `pacman`, `base-devel`, and `ninja`. Provision these
  separately as part of normal distro maintenance.
- A consumer still owns its data paths, signature policy, external
  resources, native lock identity, and invocation directory. It includes
  the toolkit task directory, not OpenArsenal's project config. Set
  `[settings.task] run_auto_install = false` in the consumer's mise config,
  or use `mise run --skip-tools`. This prevents installs **before** a
  shared task starts. Python tasks follow their defining file to the
  toolkit environment. They ignore the consumer's Python project, active
  virtual environment, and `PYTHONPATH`.

From the toolkit checkout, run these explicitly as the environment owner:

```sh
mise install aqua:astral-sh/uv
mise run py:sync --dev
mise run doctor --python
mise run py:lint
mise run py:fmt --check
mise run py:test
```

Omit `--dev` for a runtime-only environment. `py:fmt` without `--check`
explicitly edits the new Python files. Ordinary Python tasks do not
invoke uv or update the lock. Legacy tasks and plain `doctor` work
without the Python environment. `doctor --python` checks the import and
actual libalpm mapping, then reports effective host `RootDir`, `DBPath`,
and ordered repositories through `pacman-conf`. It does not open the
host databases. Host sync data remains under effective `DBPath/sync`.
It is not the published `REPO_DB` or the config used by chroot setup.

The original Phase 2 setup required manually moving an old environment
aside. Follow the [Phase 5A setup and recovery procedure](#phase-5a-handoff--python-entrypoints-and-setup)
for the current workflow. An unsupported Python minor or libalpm ABI
still requires a reviewed compatibility change.

### Validation and licensing

The same `uv.lock` (`e7615a056b085c4d2db66447ab7a126e01dfa1b165a727f47b86bcb4410eff3b`)
provisioned the following disposable containers. Both used `/usr/bin/python`
3.14.10, ABI `cpython-314-x86_64-linux-gnu`, mise 2026.11.16, and uv 0.13.10.
The upstream pyalpm release tag is `0.12.1`, pinned to
`538375f2d265830fda17d64f511aec0c12602376`. Its distribution metadata and
import report `0.12.0`. Both environments actually loaded
`/usr/lib/libalpm.so.16.0.1`.

| Distro and disposable image | Distro build inputs | Loaded libalpm SHA-256 |
| --- | --- | --- |
| Arch `archlinux/archlinux@sha256:b7bc5f08ba48a6387964fa4de01641766c8fe10d72b1afbe12517de6c0c590d8` | `python 3.14.10-1`, `pacman 7.1.0.r9.g54d9411-4`, `gcc 16.2.1+r23+gd564253eb6c8-1`, `binutils 2.47-4`, `pkgconf 3.0.11-1`, `ninja 1.13.2-3` | `1c4f35baf05e2ac6c79beb7e9a72fcc465f2407544310b244fc1bf38cfa669a8` |
| CachyOS `cachyos/cachyos-v3@sha256:9ff462b468c462138a3af9c19e214916b9e7b6cc5dbf2752cde4cc6e27df84e2` | `python 3.14.10-3`, `pacman 7.1.0.r9.g54d9411-6`, `gcc 16.2.1+r501+g4c5507b1d4e9-1`, `binutils 2.47-2`, `pkgconf 3.0.11-1.1`, `ninja 1.13.2-3.1` | `bdcf1b5e8672aec8debc60576259c8af9296d65189b3c346695c064749888411` |

Ruff and eight Python smoke tests passed offline on each distro. The
suite compares against native `vercmp`, reads isolated local and sync
fixtures, checks a consumer with its own active virtual environment, and
verifies rejection outside the supported Python minor. For recovery, the
Arch container was provisioned with libalpm from the older Arch package
`7.1.0.r9.g54d9411-1` (hash starting `94358ffd`, from
`archlinux@sha256:9b8e02df0f0a08fa8144d901932bd85d751257f83e00314053314a27ff87884f`),
then switched to the current library. Doctor rejected the old environment
without touching its stamp or the lock. A cold rebuild against the current library and
native smoke tests passed with the same lock. This tested a genuine
library replacement with the same SONAME, not a CPython minor upgrade
or a future SONAME transition. No production system packages were changed.

The guarded clean-checkout regression suite passed 69 shared Bats tests,
16 package Bats tests, and 8 Python unit tests. Contracts checked 153
recipes, 166 local checksums, 22 install-hook references, and 33 launchers.
ShellCheck, Bash syntax, and mise task validation at both scopes passed.
No guarded native or provisioning command was reached.

A fresh local run of the new Arch job passed, including the lock hash
check. The job uses a disposable container and disconnects its network
before running native checks. The image digest is pinned, but the job
still takes supported native package updates from the distro. A future
ABI break needs requalification, not an automatic interpreter download.
Both existing Ubuntu jobs are unchanged. CachyOS evidence is collected
separately. No compiled wheels, venvs, or
toolkit images are published. The new pyalpm-linked Python files carry
`GPL-3.0-or-later` only in the [approved scope](packaging-toolkit-license.md).
Confirm applicable contributor rights before public distribution and
address corresponding-source obligations before publishing binaries.

### Phase 3 prerequisites

Obtain separate approval for the planner. Keep Bash as the parity
reference and preserve provider precedence, public task behavior,
read-only previews, and provisioning only after a complete nonempty
plan. Keep native operations and resource locks in the imperative shell.
Use isolated read-only metadata snapshots as inputs to the functional core.
Requalify the Python and libalpm combination if either changes before
cutover. Do not add a second native binding strategy, automatically fall
back, or extract a toolkit repository during this phase.

### Phase 3 handoff — functional Python planner

`pkg:plan`, `pkg:build`, and `pkg:build-selected` use the same functional
Python planner. Flags, consumer and invocation roots, Bash provisioning,
publication and refresh, and the mise lock scope are unchanged. The Bash
planner is a frozen test oracle, not a runtime fallback. The tasks use
the toolkit's explicitly provisioned environment and fail if it is not
ready. They never provision Python or regenerate `uv.lock`.

- [`planner_core.py`](../.mise/scripts/planner_core.py) normalizes recipe-wide
  `.SRCINFO` fields into frozen records and builds provider indexes with
  Toolz `pipe`, curried `groupby` and `valmap`, and stable `unique`. It takes
  published facts and an explicit comparator. The initial traversal keeps
  original provider edges, then reconciles output replacements and scans
  forward repeatedly in the same order as Bash. No filesystem, live ALPM
  objects, or subprocesses enter the core.
- [`planner_cli.py`](../.mise/scripts/planner_cli.py) reads recipes and
  published archive records, uses `pyalpm.vercmp`, and consults native
  availability only when needed. `pacman-conf` supplies effective host
  settings and repository order. The binding sees private copies of cached
  sync and local metadata. A name found only in the installed DB is not an
  extra satisfaction tier. Published archives still use the checked
  `bsdtar` reader. Chroot configuration is not an input to host lookup.
- The planner rejects a scheduled recipe without valid real outputs,
  including when forced. It also distinguishes an unusable native
  snapshot from a genuine lookup miss. The former never permits a local
  fallback or an incomplete plan. Eight frozen Bash cases replay against
  the Python CLI. Seven match status, preview bytes, and diagnostics
  exactly. The eighth differs intentionally for a forced recipe without
  outputs. The producer encodes an ordered NUL-framed path list and an
  empty completion record. The Bash reader checks producer exit status,
  requires one final completion record, and rejects invalid paths,
  duplicates, missing markers, truncated records, and trailing data.
  An invalid frame never reaches provisioning or publication.

Arch and CachyOS fixture runs use distro CPython 3.14.10, libalpm 16.0.1,
pinned pyalpm source `538375f2d265830fda17d64f511aec0c12602376`, and the
unchanged `uv.lock` with uv 0.13.10. The full 36-test Python suite and Ruff
checks passed on each, including the fixture that exposes the cutover gap.
The Arch suite ran offline as an unprivileged user in the pinned Phase 2
image. The loaded libalpm and its hash differed by distro (`1c4f35ba` on
Arch, `bdcf1b5e` on CachyOS). Fixtures cover native `vercmp`, cached
metadata, provider order, architecture, damaged archives, and valid versus
tampered file-backed signatures. The candidate uses transaction-free
`pacman --sync --list` for active signatures, on private copies and with
key imports declined. This distinguishes a valid empty DB from one rejected
by libalpm, which both look empty through pyalpm's `pkgcache`. The candidate
does not refresh a database or open a transaction.

#### Native trust follow-up

The original keyboxd failure was a missing public certificate database.
Pacman gives the effective `GPGDir` from `pacman-conf` to GPGME, which runs
GnuPG. When `common.conf` selects keyboxd, GnuPG reads public certificates
from `public-keys.d/pubring.db`, not `pubring.gpg` or `pubring.kbx`. Ownertrust
is still in `trustdb.gpg`. Copying just the traditional files dropped the
public certificates, including revocations and certifications, while
leaving ownertrust entries intact. See [GnuPG's keyboxd notes](https://github.com/gpg/gnupg/blob/gnupg-2.4.9/README)
and the [libalpm GPGME setup](https://github.com/CachyOS/pacman/blob/master/lib/libalpm/signing.c).

The candidate now preserves the standard GnuPG backend and supported
trust settings. It uses the [SQLite Online Backup API](https://www.sqlite.org/backup.html)
through the stock `sqlite3` CLI for `pubring.db`. SQLite takes a consistent
snapshot, including committed WAL data, while `setpriv` Landlock rules
deny source writes, even to SQLite sidecars. The backup is not a raw
directory copy. Flat public keyring files, ownertrust, and qualified GnuPG
configuration must remain stable during capture. Private keys are never
copied. The stream of trust decisions still comes from native pacman,
libalpm, GPGME, and GnuPG. No signing key is automatically fetched or
imported. A present optional signature must verify, and a genuinely
absent optional signature does not require a trust store. `sqlite3` and
Landlock-capable `setpriv` are existing distro tools used only if the
snapshot includes a keyboxd database. No uv dependency was added.

The GnuPG home is short and private so keyboxd can open its Unix socket
even on Arch without a per-user runtime directory and with nested
`TMPDIR`. Temporary homes and their sockets are cleaned up. The disposable
fixture matrix compares both storage backends with native transaction-free
pacman using the same signed archives. It covers trusted, unknown,
untrusted, revoked and expired certificates, tampered archives, required
and optional missing signatures, inherited and per-repository trust
settings, a custom `GPGDir`, unreadable or missing trust, and concurrent
WAL writes. Tests verify source database, trust and configuration bytes
remain unchanged, that private signing material is not copied, and that
temporary directories are removed. The 59-test Python suite passed on
both Arch and CachyOS with GnuPG 2.4.9, SQLite 3.54.1, and util-linux
2.42.4. The pinned Arch run was offline and unprivileged. The lock hash
did not change. The external-layout fixture records a deliberate
fail-closed disagreement, not a pass at the production parity gate.

GnuPG 2.4.9's [keyboxd SQLite backend](https://github.com/gpg/gnupg/blob/gnupg-2.4.9/kbx/backend-sqlite.c)
does not implement read-only mode. A native public export with
`--no-autostart` failed against a stopped daemon. Allowing startup would
let it create locks and open the live database read-write. Exporting
public keys and ownertrust in separate passes also does not give a
coherent snapshot of changed trust, or preserve all policy settings on
its own. A direct native list with the source store write-protected was
not qualified for a stopped keyboxd. GnuPG also tried to create a lock
beside the external keyring during a guarded read. The kernel denied that
write, and the command failed. Disabling keyring locks is not a safe
substitute when writers can run concurrently. No fallback was added.

**Approved trust-layout deviation.** Native pacman verifies a signed cache whose
`gpg.conf` uses `no-default-keyring` and a separately configured `keyring`.
The candidate deliberately returns an inspection error for that same
valid fixture. External trust paths, active TOFU, and version-specific
GnuPG configuration are not covered by this snapshot. Do not drop such
settings, copy arbitrary files into the private home, or lower signature
policy to get a pass. The approved initial-release contract supports
the standard layouts below, not every native GnuPG configuration.

#### External keyring complexity checkpoint

The external-keyring investigation stopped without an automatic replica.
The initial release supports standard traditional and keyboxd stores at
the effective `GPGDir`, including a custom directory path. It explicitly
rejects alternate trust file layouts when they are needed for native
signature inspection. A `trustdb-name` directive is reported as
unsupported even when the default `trustdb.gpg` does not exist.

| Layout | Native fixture | Candidate |
| --- | --- | --- |
| Traditional default and standard keyboxd, also at a custom `GPGDir` | Accepted | Supported |
| Dormant TOFU with established non-TOFU model | Accepted | Supported |
| Active, conflicting, or unqualified stored TOFU | Native-dependent | Inspection error |
| Absolute keyring, primary keyring, ordered multiple keyrings | Accepted | Inspection error |
| Bare `GPGDir`-relative keyring and slash-bearing invocation-relative keyring | Accepted | Inspection error |
| Absolute or `GPGDir`-relative `trustdb-name`, symlinked keyring or trust DB | Accepted | Inspection error |
| keyboxd with an unused legacy keyring directive naming a missing file | Accepted | Inspection error |

Native transaction-free `pacman --sync --list` and the private candidate
were compared on disposable Arch and CachyOS fixtures. A manually prepared
public-only replica with the fixture's exact paths and ring order verified
the same cached archives. This showed the minimum data needed for those
known layouts, not a reliable way to discover it automatically. Bare and
slash-bearing relative names are not interchangeable. GnuPG also ignores
legacy keyring directives in keyboxd mode, so inferring required files
from those directives without checking the native mode can reject a valid
store. See the [GnuPG configuration options](https://gnupg.org/documentation/manuals/gnupg/GPG-Configuration-Options.html).

Two shortcuts failed on both distros:

- Guarded native verification against the configured source files worked
  after native verification had warmed the trust cache. Under the same
  read-only guard, the cold, still-valid fixtures failed. A stopped
  keyboxd also could not initialize its source store under the guard.
  Verification cannot depend on whether another process previously
  wrote trust state. Source bytes stayed unchanged during the guarded reads.
- Reversing two rings holding the current and revoked copies of one
  certificate reversed the native decision. Merging them rejected the
  same valid signature that the original current-first layout accepted.
  A union of exported keys is not an equivalent verification input.
  Additionally, GnuPG `--show-keys` read exported OpenPGP packets but did
  not read a native `.kbx` keybox in the format probe. A raw copy of
  arbitrary configured paths cannot be called a public-only snapshot.

Automatic support would need to reproduce GnuPG configuration and path
resolution, preserve ring order and format, identify public-only inputs,
and obtain a coherent generation of all certificates and trust files
under concurrent changes. Per-file stamps reject observed replacements,
but they do not make an arbitrary multi-file configuration atomic. The
imperative adapter already owns private repository copies, signature
checks, keyboxd backup, and cleanup. It should not also own a general
GnuPG relocation engine. Regressions record native ring-order behavior and
verify source-file preservation and fail-closed handling of an observed
flat-file replacement during capture. All 70 Python tests passed on both
distros, including the regressions that record remaining disagreements.
Ruff and mise task validation passed at that checkpoint without changing
production routing.

The simpler native alternative is a coherent public-only replica supplied
by the trust-store owner. Pacman and GnuPG can verify against that replica
with their original policy and ordering, using normal locking on the
replica. That contract is deferred. The explicit initial-release scope
excludes native-valid alternate files until a supported layout is
available. The toolkit does not alter trust configuration or route failed
inspections to Bash. No new trust service or verifier was introduced.

#### Dormant TOFU compatibility

The prior presence-only check rejected OpenArsenal's valid standard
traditional layout. GnuPG 2.4.9 saves PGP rather than TOFU in trust
databases it writes, but `auto` still reads the stored model identifier.
For a home with a dormant `tofu.db`, qualified home options must select
one non-TOFU model and system GnuPG overrides must be absent. For implicit
or explicit `auto`, GnuPG must report an unambiguous Classic or PGP `tru`
record from the exact copied `trustdb.gpg`. The probe has no keyring and
must leave that trust record unchanged. It is advisory only and never
sets the trust model used by native pacman. Active, conflicting, and
unqualified stored TOFU still fail closed. No TOFU state is copied.

On Arch and CachyOS, 126 tests passed, including native parity for
traditional and keyboxd fixtures with cold and warm trust caches,
inactive TOFU under PGP, explicit auto and the default model, and trusted,
invalid, untrusted, expired, and revoked signatures. The read-only host
preflight checked `/etc/pacman.d/gnupg` using a private copy of the public
trust inputs. Its native record was `tru::1` (PGP), no `tofu.db` was copied,
and source metadata and effective pacman policies stayed unchanged.

Both ty 0.0.115 and Pyright 1.1.414 accepted the actual core and identified
a wrong comparator return type in a disposable probe. Neither demonstrated
enough additional value to require it. ty is the simpler candidate to
revisit. Neither is in the lockfile. Ruff covers the probe and candidate
modules. The production plan task is exercised from an independent
consumer with its own Python environment and a separate invocation
directory. Guarded Bash tests check the complete build frame, exact
setup order and statuses, publication, and overlapping and disjoint
resource locking. Native tests cover a valid handoff, missing or stale
environments, and unsupported trust that cannot reach setup.

Compared with Phase 2, the two Python modules add 971 lines. In the
production planner paths (those modules, the `pkg` libraries and task
entrypoints), there are 1,190 additions and 713 deletions, for a net
increase of 477 lines. Bash alone is down 494 lines in that scope. The
obsolete resolver was removed from production. Bash retains the
executor, chroot and repository operations, and catalog/version helpers
still used by `pkg:update`. No process count or runtime improvement is
claimed. To roll back routing, revert the signed cutover commit. No
system packages, published DBs, or
chroots were changed. The combined planner and applicable tests use the
[scoped GPL license](packaging-toolkit-license.md). Confirm Phase 3
contributor rights before any public distribution.

#### Final cutover validation

The production cutover at `7f241b59` passed 130 Python tests on each of
disposable Arch and CachyOS with the same unchanged `uv.lock`. That suite
includes the frozen Bash reference, Hypothesis ordering checks, real
planner invocations, and traditional and keyboxd signature parity against
transaction-free native pacman. Active or ambiguous TOFU and unsupported
trust layouts failed before setup. Ruff lint and format checks passed on
both distributions.

A guarded clean checkout of the cutover commit passed all 72 shared Bats
cases, 16 package Bats regressions, and eight package contract unit tests.
The contract scan checked 153 recipes, 166 local source checksums, 22
install hook references, and 33 launchers. Root and package-scoped mise
validation, ShellCheck, Bash syntax, actionlint, and `git diff --check`
also passed. The checkout stayed clean without creating a virtual
environment or calling any guarded system or provisioning command.
This is local validation. No branch or CI run was published.

### Phase 4 handoff — installed version reporting

Phase 4 starts from `9652473cc91473f7a46c1caf77722e5586812f70`.
The [frozen Bash tasks](../tests/fixtures/installed-bash/) were captured
before implementing either candidate. The checker replay compares the
new public task with the reference on the same isolated consumer inputs.
It covers split output and first-event precedence, duplicate and malformed
events, strict and non-strict reports, the NCCL tag exception and Git
commits, private token and config modes, state-write refusal, timeout
escalation, process and group signals, and TTY progress. Early source
errors and valid empty results are separate cases. Tests compare stdout,
stderr and status, normalize only invocation-specific diagnostic
provenance, and check native command arguments and recipe working
directories. Hypothesis tests ensure later events cannot replace the
first match or collapse duplicate recipe rows.

- **Migrated `check-installed` reporting.** The
  [Bash task](../.mise/tasks/check-installed) still owns recipe discovery,
  the checked local-only `pacman -Q` input, the native `nvchecker`/GNU
  `timeout` launch, terminal progress, and cleanup traps. It never runs
  `makepkg`. [`installed_check.py`](../.mise/lib/pkg/installed_check.py)
  decodes each log once, groups its events in encounter order with Toolz,
  uses the native `pyalpm.vercmp` comparator for supported releases, and
  groups ordered immutable report rows with curried `groupby` and
  `valmap`. The module also verifies the private stateless config using
  `tomllib` before nvchecker can read it. The checker does not open sync
  databases or trust stores. No planner, update or repository policy is
  shared and no dependency or lockfile changed.
- **Corrected `pkg:select-installed` and kept its Bash mapper and writer.**
  Native pacman can return success when libalpm logs a failed descriptor
  read. It can also print a plausible Packager for a descriptor that
  omitted identity or ended in a truncated field. The approved
  correction requires clean native status and diagnostics. For an
  actual output present in both the local inventory and the named sync
  repo, it checks the matching local descriptor under the effective
  `pacman-conf DBPath`. The check asserts framing and single Name,
  Version, and Packager stanzas without sourcing metadata or deriving
  package facts from the file. Pacman remains the source of those
  facts. Its `None` display placeholder is not evidence of provenance.
  A missing, unreadable, corrupt, or incomplete relevant descriptor
  fails before preview or replacement, leaving the prior selection's
  bytes and mode unchanged. A genuine package miss is still a nonmatch.
  The associative-key order, repository-directory order, preview bytes,
  same-directory writer, and resource lock are unchanged.
- **Deferred the structured selection adapter after requalification.**
  The pinned binding can return the same name, version, and Packager
  for both complete and silently truncated descriptors. It returns a
  cache entry with a null Packager even when the local descriptor is
  missing. Neither a successful cache lookup nor library diagnostics
  reliably establish completeness. An adapter would still need the
  local descriptor check and a checked, trust-preserving named-sync
  read. A second read path did not earn its complexity. No package
  database framework, trust machinery, or Python runtime was added to
  selection. Native fixtures replay valid cases against the frozen Bash
  task, and separately assert the approved refusal cases.
- **Intentional compatibility change.** `check-installed` now requires
  the explicitly provisioned toolkit-owned Python environment. Missing
  and stale environments fail before installed inspection with the
  existing readiness diagnostic. The task ignores foreign environments,
  never provisions, and does not fall back to Bash. The
  `pacman`, `nvchecker` and `timeout` command requirements remain.
  `jq` remains a dependency of the frozen oracle in native CI only as
  far as this task is concerned.

Consumer repositories still own configuration, recipes and resource
paths. The checker is still repository-local policy that consumers may
exclude or override through native mise includes. A fixture invokes it
via an include from a different config and invocation directory with a
foreign Python environment. The selection resource lock and
`repo:maintain` chain are unchanged and retain the previous cross-invocation
regressions. No production chroot, package database, repo, or trust store
was changed. The new Python module and applicable test harness use the
[scoped GPL terms](packaging-toolkit-license.md).

The original checker migration added 279 and removed 126 production
lines, net +153. The bounded follow-up adds three lines to the Python
module, making the checker 282 added and 126 removed, net +156. The
selection safety correction adds 48 and removes nine, net +39.
Including the two lint/format task updates, the total production diff
under `.mise` adds 332 and removes 137 lines, net +195. Frozen oracles,
tests, CI, and documentation are counted separately.

The original strict synthetic workload (nine installed recipe rows,
five mocked upstream calls) traced **30 task-boundary external launches
in Bash and 23 after migration**, including both readiness checks.
The original median was **0.556 s in Bash and 1.097 s in Python** over
nine alternating runs on CachyOS. The count excludes forked shell
internals and commands inside the fixture upstream process.

The fixture started 15 Python interpreters, including both readiness
checks. Plain startup measured 9.9 ms median. The fingerprint and binding
checks measured 36.8 ms and 69.2 ms median. There is one checked native `pacman -Q`
read, not one per recipe. Import tracing found that keyfile and config
invocations were paying about 19 ms just to import Toolz. Move that
import to the event and report paths only. A separate nine-run paired
replay, with identical report bytes and statuses, measured 1.101 s
eager versus **0.920 s** with deferred imports. The count stayed at
23. Both readiness checks, the native read scope, and signal
boundary are unchanged. This mocked workload contains no network
latency and is not faster than Bash.

Validation passed on isolated Arch and CachyOS with CPython 3.14.10,
the unchanged pyalpm and Toolz pins, and each distro's libalpm. The
full native suite passed 177 tests on each, including Phase 3's existing
trust fixtures. Ruff lint and format passed on both. A fresh checkout of
the baseline with the candidate applied passed guarded `test:all`
without a toolkit venv or production command invocation. It ran 72
shared Bats cases, 16 package regressions, and eight contract unit
tests. Package contracts verified 153 recipes, 166 source checksums,
22 install hooks, and 33 launchers. ShellCheck, Bash syntax, actionlint,
mise validation at both scopes, and `git diff --check` passed. The lock
hash was unchanged. Final Ponytail Review retained the existing
native process and file boundaries and rejected further shared
abstractions until two consumers need them.

Roll back the checker by reverting its signed routing commit and keeping
the frozen tests. It is read-only. The selection safety correction is
independently reversible, but its predecessor can overwrite a saved
selection on incomplete inspection. Revert that correction only as an
explicit decision, and use a known-good copy to recover any previously
replaced file. Git does not restore mutable selection bytes.

#### Prerequisites carried forward from Phase 4

Obtain Phase 6 approval before changing recipe update, codec, or import
paths. Retain their native tools and independent
behavioral references, including exact-dependency deferrals, VCS rebuild
advice, file modes, and paired-file recovery. Do not carry the installed
comparison policy into release or VCS updates. Any future installed
selection cutover needs independent evidence of complete, read-only
native facts against the already approved corrected contract.
Confirm contributor rights before publication.

## Phase 5A handoff — Python entrypoints and setup

Phase 5A moves `doctor` and `py:sync`, `py:lint`, `py:fmt`, and `py:test`
to direct Python mise file tasks, qualified on the minimum mise 2026.11.14.
They keep the existing descriptions and usage metadata and load stdlib code
from their defining toolkit checkout, not the consumer's working directory.
The bootstrap uses the distro interpreter in isolated mode without loader
overrides, and it does not need Toolz or pyalpm to start. Only the native
probe inside the toolkit venv imports the binding and Toolz. Plain `doctor`
checks the same host tools in the same order. The Python diagnostic checks
the actual interpreter and libalpm mapping and calls `pacman-conf` for effective
host configuration, without opening a package database.

### Setup and recovery

From the toolkit checkout, install the pinned uv with
`mise install aqua:astral-sh/uv` and run `mise run py:sync`. Add `--dev`
when you want Ruff, pytest, and Hypothesis. The default on a fresh setup is
still runtime-only. Both valid profiles are left untouched by a plain
`py:sync`, without calling uv. Requesting development tools from a
runtime-only environment reports the missing group. A stale project or lock,
an incomplete setup, and a changed or unsupported native ABI have distinct
diagnostics. Plain `doctor` does not depend on any venv.

- Run `mise run py:sync --rebuild` (add `--dev` for development) to
  replace an environment. The old real directory is kept at the printed
  `.venv-backup.*/.venv` path. An environment is built at the final
  `.venv` path so absolute script paths remain valid. The backup is not
  meant to run at its backup path. Symlinks and non-directories are refused.
- uv uses the committed lock, a sanitized environment, and no wheel
  cache. Readiness is published by atomic rename only after the binding,
  Python ABI, libalpm path and hash, and requested group have been checked.
  A failed setup leaves its backup and any partial destination for inspection.
  It never automatically restores a backup or marks partial state ready.
- For recovery, stop toolkit Python tasks, retain or move aside the incomplete
  destination, and retry explicitly. If manually returning a known-good
  backup to the original path, run `mise run doctor --python` before using it.
  Returning a backup does not bypass the fingerprint check. Remove a legacy
  `.venv.setup` guard only after verifying that no Phase 4 setup is running.
  When the native stack is unsupported, request a reviewed compatibility
  change instead of repeatedly rebuilding.

The environment lease is separate from mise's existing package resource
locks. A checkout-directory flock is exclusive during setup and shared by
the dev tasks, the Python doctor, and the remaining planner and checker
launchers. A child using the environment keeps the same open description,
even if a setup process is interrupted. Two consumers sharing one toolkit
cannot race its environment replacement even if their mise state directories
differ. This is a cooperating, same-checkout lock. Manually editing `.venv`
or running older toolkit code or ad hoc interpreters is outside that guard.

### Verification and scope

The frozen Bash copies came directly from Phase 4 main
`862ddcc658b5124190653f713a8fa615725ad74d`. Independent fixtures replay
plain doctor with missing tools and with a complete toolchain, and record the
prior refusal to reuse an existing environment. The Python suite exercises
isolated imports, task inclusion, aliases, local overrides, nested execution,
runtime and development profiles, stale inputs, damaged readiness stamps,
interrupted replacement, and provisioner/consumer exclusion. Setup and
readiness diagnostics deliberately changed to distinguish recovery cases.
The old Bash-only `DEBUG=1` tracing is not carried into the Python tasks.

The guarded clean-checkout run passed 72 shared Bats cases, 16 package Bats
cases, and 8 Python package-contract tests covering 153 recipes, 166 local
checksums, 22 install-hook references, and 33 launchers. Native Arch and
CachyOS fixtures each passed all 195 Python tests offline. The pinned uv also ran
real Arch runtime setup and development rebuild, and CachyOS development
recovery from an incomplete setup, in disposable namespaces. Ruff lint and
format, ShellCheck, Bash syntax, actionlint, `git diff --check`, and mise
validation at both scopes passed. `uv.lock` and `pyproject.toml` are
unchanged. No production database, trust store, repository, or chroot
was changed.

Under `.mise/` the production diff is 527 added and 249 removed lines
(net +278). The increase covers explicit recovery, locking, native and
group validation, and differentiated diagnostics. Five Bash entrypoints
and the old standalone readiness implementation are retired. The frozen
oracles, new tests, CI changes, and documentation are outside that count.

The old readiness script is gone from production. `.mise/lib/python-env.sh`
is a compatibility bridge for `check-installed` and the planner helper used
by `pkg:plan`, `pkg:build`, and `pkg:build-selected`. `.mise/lib/task.sh`
still supplies Bash initialization, argument decoding, and root dispatch to
the remaining Bash task families. Frozen test fixtures retain the old
entrypoints for independent replay. Existing Bats cases and package sources
were not edited. No package acquires a Python runtime dependency.

The substantive toolkit lives under `.mise/lib/`. `.mise/tasks/` is for
thin dispatch, executable shebangs, and mise metadata. `.mise/config.toml`
owns orchestration, tool versions, and package resource locking.
`.mise/vendor/` is for vendored development dependencies, while
`pyproject.toml` and `uv.lock` remain canonical at the toolkit root.
Phase 5A establishes the import convention without moving the existing
planner, checker implementation, or codec script out of `.mise/scripts/`
ahead of their domain cutovers.

The remaining Bash task families are installed selection and checker
orchestration, recipe updates and AUR imports, codec logic, repository
inspection/mutation and cache tasks, and chroot/build orchestration.
Declarative mise tasks such as `repo:maintain` are not Bash replacements
to translate needlessly. Test helpers, upstream packaging code and package
hooks, runtime/launcher scripts, and Bats are not toolkit retirement targets.

Roll back the Phase 5A implementation with signed reverts, keeping the
independent oracle if helpful. The Phase 4 probe reads an exact legacy
fingerprint, so it may reject a Phase 5A stamp. Retain any backups and use
Phase 4's explicit fresh provisioning before using rolled-back tasks;
do not edit a readiness stamp to bypass the check. Git does not reverse
ignored environment or external filesystem changes. Verify contributor
rights before publication. See the [licensing scope](packaging-toolkit-license.md).

## Phase 5B handoff — installed workflows and small tasks

Four public mise file tasks now dispatch into toolkit-relative Python modules.
The Phase 5A reference is `dec493f78b599d13c3dade08aead07a42ee7668a`.
The executable task files retain their flags, aliases and mise resource locks.
Three use isolated distro Python and its standard library before provisioning.
Only the checker needs the toolkit environment.

| Task | Implementation and acceptance evidence |
| --- | --- |
| `repo:config` | `.mise/lib/repo/config.py` reads the consumer's three configuration values. Reference replay covers exact stanza bytes and each missing-variable diagnostic. Independent mise consumers supply their own names, paths and signature policies. |
| `pkg:clean` | `.mise/lib/pkg/clean.py` collects all candidate log directories before printing or deleting. Open directory descriptors, inode checks and directory-relative recursive removal confine deletion when a recipe path is replaced. Tests compare preview, force, empty scans and permission errors, interrupt discovery and replace a scanned parent with an external symlink. An unreadable unrelated directory also aborts the full scan and preserves every log. |
| `check-installed` | `.mise/lib/packaging_env.py` checks prerequisites and leases the toolkit environment, then executes `.mise/lib/pkg/installed_check.py` once. The worker discovers existing `.SRCINFO`, reads checked `pacman -Q` output, and keeps immutable report rows in memory. Toolz indexes events and groups rows. pyalpm compares versions. GNU timeout and nvchecker still run per eligible recipe. Tests cover first-event and split-output behavior, NCCL policy, strict status, token redaction, private files, state-write safeguards, TTY output, real escalation, INT/TERM and cleanup. A directory at `.SRCINFO` emits the reference read diagnostic and scanning continues. An unreadable or dangling metadata file fails the check. |
| `pkg:select-installed` | `.mise/lib/pkg/installed_selection.py` indexes actual `pkgname` declarations per recipe, then checks named repository membership, descriptor completeness and exact packager equality. It uses checked `pacman` queries and resolves the local DBPath through `pacman-conf`. Only selection retains the existing `makepkg --printsrcinfo` fallback. Tests cover invalid descriptors, partial native results, named repositories, empty lists, destination modes, interrupted replacement and symlinks. |

**Approved selection change.** Each recipe counts once per declared output.
Check all relevant provenance before deciding or writing. Unique qualifying
outputs select recipes first. Visit shared qualifying outputs in ascending
filesystem-byte order and skip any already covered. Prefer an exact-name
directory only among the recipes that declare the output. Otherwise warn.
Emit selected directories in recipe traversal order. In the overlapping
`affine` and `affine-git` fixture, Phase 5A selected the latter and Phase 5B
selects the former. Native query order, the first failing descriptor, and
the order and suppression of ambiguity warnings follow the approved rule.
A failed inspection preserves saved bytes and mode. Apply stages in the
destination directory with private permissions and atomically replaces the
directory entry, including a valid symlink. Preview does no writing.

**Independent evidence.** The frozen Phase 5A task and policy blobs live in
`tests/fixtures/phase5a-installed/`. The earlier independent Bash oracles still
exercise the Phase 4 reporting contract and descriptor safety correction.
The initial reference run passed 37 cases. Before public dispatch the checker
passed 15 focused parity cases and selection passed 27 cases. Bats continues
to invoke the public task for selection end-to-end. In-process Bash function
and external-tool fault injection retain test-only references. Python tests
inject faults at the new scan and replacement boundaries. A separate mise
consumer holds its resource lock while both the cleaner and selector queue,
then verifies both completed against its own files. The checkout lease also
protects the active checker from an environment rebuild.

**Checker benchmark.** On the same seven-recipe fixture on CachyOS, nine
alternating pairs ran the Phase 5A executable and the new executable with
the same installed data, fake token, five fixture timeout/nvchecker runs and
strict report. Every run matched stdout, stderr and exit status. Median
elapsed time fell from 1.040 s to 0.489 s (53%). A separate Linux process
trace counted 56 successful execs before and 26 after, including the task,
interpreter dispatch and fixture wrappers. The number of reporting-worker
invocations fell from 13 to one. Both versions performed one installed query
and five upstream checks. Earlier Phase 4 counts measured task-boundary
commands and used a different counting method. Live upstream latency will
affect end-to-end runtime.

**Size and remaining Bash.** Against Phase 5A, rename-aware Git line counts
under `.mise/` are 650 added and 417 removed, net **+233**. Production
Bash decreased by 380 physical lines and Python increased by 613. Fixtures,
tests, CI and documentation are outside these counts. The checker rows file,
per-recipe interpreter dispatch, Bash selection query/mapper/writer and four
substantive Bash task bodies have been retired.

| Retained Bash | Production callers or owning workflow |
| --- | --- |
| `pkg/list.sh` request-file reader | `pkg:plan`, `pkg:build-selected`, `pkg:update`. These tasks parse an existing list of requests. |
| `repo/config.sh` stanza helper | `chroot::enable_repo` in `chroot.sh` writes repository stanzas during chroot setup. |
| `python-env.sh` | `pkg/planner.sh` launches the planner for `pkg:plan`, `pkg:build` and `pkg:build-selected`. |
| Remaining Bash task files (13) and their task, package, repository and chroot helpers | `aur:import`, `pkg:update`, `pkg:plan`, `pkg:build`, `pkg:build-selected`, `repo:create`, `repo:refresh-sync`, `repo:update`, `repo:clean`, `repo:prune`, `chroot:create`, `chroot:update`, `chroot:destroy`. |
| `.mise/scripts/codec-ref.sh` | The Chromium and Vivaldi FFmpeg `update-ffmpeg-ref.sh` entrypoints dispatch to this resolver. Planner, codec and version helpers remain under `.mise/scripts/` for their owning phases. |

**Final validation.** The offline native suite passed all 215 pytest cases
on Arch (83.33 s) and CachyOS (78.60 s), including Hypothesis properties,
independent consumers, native package databases, timeout escalation, failure
recovery, trusted imports and resource locks. Each run passed Ruff lint and
format checks, native readiness and the lockfile digest check. The guarded
clean-checkout suite passed 72 shared and 16 package Bats cases, 8 package
contract unit tests, and contracts over 153 recipes, 166 checksums, 22 install
hook references and 33 launchers. Bash syntax, ShellCheck, actionlint, mise
2026.11.14 validation in both scopes (30 and 32 tasks) and `git diff --check`
passed. The clean checkout required no virtual environment. The native
command guard recorded no host operation. All package sources and runtime
dependencies stayed outside the change.

**Licensing and rollback.** The four entrypoints, their Python libraries and
applicable tests use the established GPL-3.0-or-later scope. Existing attribution
and frozen Bash source licenses are retained. Confirm rights for Phase 5B
before publication. See the [licensing scope](packaging-toolkit-license.md).

Use signed reverts in reverse dependency order for integration follow-ups
and affected task commits. Keep the test-only oracles available for replay.
Reverting selection restores the Phase 5A descriptor safeguards and original
ambiguity behavior. Reverting the checker restores the Bash driver and its
matching Python module together. Git cannot recover deleted logs or an
earlier user selection. Restore those separately from a known backup.

**Phase 6 prerequisites.** Begin from an approved, merged Phase 5B baseline
in a fresh branch and thread. Capture independent references for recipe
updates, codec updates and AUR imports, including their public entrypoints,
dry runs, network-failure fixtures, native arguments, locking, recovery
copies and paired recipe/metadata replacement. Preserve package runtime
boundaries and qualify each workflow before removing its Bash implementation.

## Phase 6 qualification

The [maintenance suite](../tests/packaging-python/test_maintenance_contract.py)
checks 15 cases recorded at [`70bfa5bf`](https://github.com/OpenArsenal/Packages/tree/70bfa5bf22e5138706f02c75569024b40b61d7a1).
The [fixture](../tests/fixtures/phase6-maintenance/) supplies controlled native
commands and expected streams, statuses, arguments, working directories, file
contents, modes and symbolic links. Fault tests also exercise returns after
actual renames and a competing importer.

| Workflow | Production path and native boundary | Qualified behavior |
| --- | --- | --- |
| Recipe updates | `.mise/tasks/pkg/update` loads the isolated environment worker, then `.mise/lib/pkg/update.py`. The planner and updater use `.mise/lib/pkg/catalog.py` for recipe facts and provider ordering. | Explicit names and selection files, check, list, JSON, apply, release/VCS classification, exact dependencies, and codec-specific manual advice. Native pkgctl owns release checks and upgrades, makepkg emits candidate metadata, and pyalpm compares versions. The explicit toolkit environment and shared checkout lease apply even to release-only checks. |
| Codec updates | Both package-local `update-ffmpeg-ref.sh` files forward to `.mise/lib/pkg/codec.py` under isolated distro Python. | Explicit versions edit the caller-relative PKGBUILD, replace a symlink entry with a regular file and publish mode 0600, matching the manual reference. Latest mode validates upstream versions, ABI, checksums and generated metadata in the staged recipe. The shared resolver checks Chromium tags in descending patch order. |
| AUR imports | `.mise/tasks/aur/import` uses isolated distro Python and `.mise/lib/aur/import_recipe.py`. | Shallow native Git clones, source selection and fallback, completed imports in input order, adjacent staging and forced replacement with GNU exact-target moves. Validation requires a regular PKGBUILD. Imported files remain data until the maintainer reviews them. |

**Approved deviations from the Bash reference.** Codec resolution falls back
only after curl completes with HTTP 404. A transport failure, including curl
status 44, stops the resolver. A SIGTERM during codec publication reports
each retained original and preserves exit status 143. A forced import
refuses a destination entry that appeared, disappeared or changed identity
during cloning. An entry arriving after backup remains in place, and the
original remains at the reported recovery path if restoration collides.
The fourth approved correction governs native dependency inspection below.

### Native exact-dependency inspection

The frozen Bash preflight let pacman create `local/ALPM_DB_VERSION` in an
empty database and treated any nonzero lookup status as an unavailable
target. The approved correction requires an initialized, readable local
database and complete repository metadata before using native lookup.
An inspection error stops the update before recipe publication or further
dependency resolution. A genuine miss still permits the published and local
recipe checks. Native architecture exclusions preserve that fallback.

The updater runs pacman's existing `--sync --print --print-format %n
--noconfirm --nodeps --nodeps` probe in a private, recursively read-only
mount view. It uses the effective pacman configuration, including includes
and custom DBPath, and drops namespace capabilities before inspection.
The distro's existing util-linux tools and unprivileged namespaces are
required for this operation. Native signature decisions use the qualified
public-only GnuPG copy in `.mise/lib/pkg/native_trust.py`. The planner and
updater share that helper. Each inspection has private writable scratch.
If inspection fails, check the reported database path, permissions,
configured cache and namespace availability before retrying. Database or
trust repair is an operator decision outside this task.

On disposable Arch and CachyOS, the native gate checked hits, misses,
uninitialized and damaged databases, signed archives with cold and warm
traditional and keyboxd stores, and a write-denied native process that
exited successfully. The before/after checks cover bytes, modes, links and
a denied timestamp change. The multi-recipe regression verifies that the
next recipe is never started after a failed inspection.

### Publication and recovery

`.mise/lib/pkg/staging.py` copies tracked and permitted untracked working
files from Git recipes, including ignored selected metadata. Non-Git recipes
use `cp -a`. Both workflows validate candidates before publication and
prepare temporary replacements in the destination directory. The file
renames are sequential. Stop other maintenance before inspecting a partial
publication or restoring files.

- A release update saves the original PKGBUILD in `.PKGBUILD.backup.*` and
  checks the candidate bytes before restoring it after a metadata rename
  failure. Check the current .SRCINFO against the matching recipe revision
  before resuming. A retained backup path appears in the diagnostic.
- Codec latest saves the original files, with their modes, in the reported
  `.PKGBUILD.codec-*` and `..SRCINFO.codec-*` files where originals existed.
  Compare both live files with the matching backups before restoring the
  pair. An originally absent .SRCINFO has no backup. Successful publication
  removes its temporary files.
- A forced import preserves the original entry in
  `.import-backup.*/original`. Inspect the current target and retain a
  competing entry separately before deciding where to restore the original.
  The task uses a no-clobber restore and prints the retained path.

The update and import tasks keep the consumer's mise state lock. Standalone
codec wrappers retain their direct-call contract. Serialize direct calls with
other maintenance yourself. Toolkit-relative imports exclude consumer Python
modules. Missing or stale updater environments fail before pkgctl. Codec and
AUR entrypoints run before the toolkit environment has been provisioned.

### Bash retirement and measured cost

Removed the production codec resolver and synchronization scripts, the
pkg-version script, and the Bash update, catalog and spec helpers. The Phase 6
workflows have no Python-to-Bash resolution or staging subprocess. Release
updates keep native pkgctl and makepkg. The updater's published-repository
lookup uses bsdtar. The Phase 3 planner still calls `repo::db_records` in
`.mise/lib/repo/inspect.sh`. Repository clean and prune also use that reader.
Build publication and repository clean still use the Bash metadata outputs
reader. Repository mutation, chroot, build, task dispatch and the Bats
installation helpers retain their current callers.

Against the Phase 5B baseline, 1,172 production Bash lines were retired and
six were added in the forwarding wrappers. Bash fell from 2,785 to 1,619
lines. Python grew from 2,730 to 4,133 lines. The production diff added 2,076
lines and deleted 1,839, for a net increase of 237. Counts include comments
and blanks under `.mise/lib`, `.mise/scripts`, `.mise/tasks` and the two
package-local wrappers. Frozen references, tests and documentation are
excluded. The Bash retirement count includes the entire old Bash file when
a task changes language.

Nine fresh pairs per fixture alternated reference and candidate execution
order on one CPU in an offline CachyOS environment. Timing covers process
launch through exit. A separate trace counted successful program executions
and their binaries. The native invocation counts at the original tool
boundaries matched in every pair. Both deferral cases ran the actual pacman
on identical initialized fixture databases. The candidate also made four pacman-conf queries inside its
read-only view.
All twelve cases used fewer executions. Ten had higher median runtimes,
including all updater cases with the environment readiness check. The codec
latest and already-synchronized fixtures had lower medians. These timings
include controlled native tools and fixture-sized databases.
[Raw paired timings, native calls and executable counts](phase-6-maintenance-benchmarks.json).

| Fixture | Bash median [min–max], ms | Python median [min–max], ms | Executions, Bash → Python |
| --- | ---: | ---: | ---: |
| recipe / release | 70 [63–78] | 299 [284–314] | 10 → 5 |
| recipe / list | 87 [85–95] | 293 [283–311] | 14 → 6 |
| recipe / mixed | 105 [97–111] | 300 [293–314] | 11 → 5 |
| recipe / apply | 147 [142–160] | 347 [339–362] | 46 → 8 |
| recipe / defer | 215 [200–248] | 598 [555–646] | 47 → 27 |
| codec / exact | 37 [37–40] | 63 [62–67] | 17 → 6 |
| codec / fallback | 61 [61–84] | 85 [84–108] | 20 → 7 |
| codec / latest | 210 [209–272] | 197 [196–199] | 29 → 13 |
| codec / noop | 209 [208–226] | 197 [196–244] | 29 → 13 |
| aur / import | 41 [41–63] | 56 [56–72] | 10 → 4 |
| aur / auto | 64 [63–65] | 78 [78–80] | 12 → 5 |
| aur / forced | 43 [42–44] | 57 [57–59] | 13 → 6 |

### Integration and rollback

The full offline suites passed 315 pytest cases on Arch (141.18 s) and
CachyOS (140.78 s), including Hypothesis, cold and warm signature checks, interruption after
publication, independent consumer imports and shared resource locking.
Ruff lint and format, Python readiness and the uv.lock digest passed on each.
Both native environments ran offline as an unprivileged user, with separate
distro libalpm builds. The Arch fixture supplied Git and its compression
library from cached Arch packages. The guarded fixture checkout ran without
a toolkit venv. Its suite covers 72 shared Bats tests, eight contract unit
tests and 16 package Bats tests, with 153 recipes, 166 local source
checksums, 22 install hook references and 33 launchers. ShellCheck, Bash
syntax, actionlint and mise task validation passed (30 root and 32 package
tasks). The final recovery review added regressions for an OS error starting
the AUR install move and interruption during codec backup cleanup.
Shared CI parses the standalone codec and import paths with Python 3.11
syntax rules so a newer formatter cannot silently raise their syntax requirement.
The scoped GPL-3.0-or-later coverage includes the maintenance entrypoints,
libraries and tests. The native trust helper retains its Phase 3 notice,
and frozen source retains its existing attribution. Confirm contributor
distribution rights before publication. See the
[toolkit licensing scope](packaging-toolkit-license.md).

**Native CI.** Docker provisions the pinned Arch userspace on the disposable
GitHub-hosted VM. Root installs distro tools and creates the toolkit account.
That account provisions the locked Python environment. The runner stops the
container and extracts its filesystem as the runner user. The offline step
runs as the matching non-root UID with zero effective capabilities in
Bubblewrap, with private process and network namespaces, a read-only system
tree, writable guest workspace and home, and fresh temporary directories.
Only the Arch userspace is mounted. The step clears inherited environment
variables and compares uv.lock with the Git commit before and after testing.

The native job pins the Ubuntu 22.04 runner for nested unprivileged namespace
support. Requalify the launcher on a successor image before the scheduled March
2027 brownouts. GitHub will retire this runner on April 17, 2027.
[GitHub runner retirement schedule](https://github.com/actions/runner-images/issues/14254).
Bubblewrap is a CI fixture dependency. Restricted consumer environments
still fail closed when they cannot create the probe's read-only view.
The offline workflow step passed all 315 tests in the local Arch rehearsal
(226.84 s for pytest). An independent CachyOS run with a disposable package
database passed all 315 (185.88 s). Both runs passed lint and format checks
and preserved the lockfile bytes. The first hosted execution occurs when the
branch is published.

Use signed reverts in reverse dependency order to roll back a cutover.
Coordinate the updater and its safety correction together. Restoring the
unprotected native probe would reintroduce database initialization during
preflight. Recover changed recipe data from the reported files or a known
backup. A code revert does not restore a working recipe.

Phase 7 requires a reviewed, merged Phase 6 baseline, a fresh branch and
separate authorization. Repository read and mutation orchestration, build
and chroot policy, alternative GnuPG trust layouts, production builds and
publication remain deferred.

## Phase 7 handoff — Python repository inspection and maintenance

Phase 7 started at `6a1ccc72` (PR #78). Five repository task files now dispatch
to Python under [.mise/lib/repo](../.mise/lib/repo/). The public task names,
flags, help, aliases, and lock names match the frozen reference. The native
mise definition still runs update → clean → prune → host sync refresh.

### Published records and native operations

`records.py` opens the configured `REPO_DB` through bsdtar and reads its
PAX output as a stream. Each package directory must have one regular
`desc` member with its own name and version. The reader drains the stream,
checks the producer exit status and checks the database identity before
returning an ordered tuple. Each immutable package carries its optional
filename and its own ordered provides. This preserves duplicate identities,
versions and provider ownership until the consumer applies its policy.
Tests cover uncompressed tar, gzip, bzip2, xz and zstd. An absent database
can represent an unpublished repository. A broken link or invalid database
fails inspection.

| Consumer | Inputs, decisions and native boundary |
| --- | --- |
| Planner and recipe updater | Both project the checked records directly in Python. The planner keeps package/version rows and provider/owner pairs. The updater groups versions and aliases for its own dependency policy. The Phase 3 trust adapter and Phase 6 read-only native dependency probe retain their existing boundaries. |
| `repo:create` and `repo:config` | Isolated distro Python checks writability or formats explicit repository configuration. Creation uses the calling owner and group and privileged `install -d -m 0775` when needed. |
| `repo:update` | Validate selected archive identities with `pacman -Qp`, group by package, select the newest with `pyalpm.vercmp`, then validate destinations and the published database. Preview prints the selected paths. Apply runs `repo-add` with the original flag order, optional embedded signatures and help-probed lock support. |
| Private build publication | The Bash build loop passes its recipe and pre-build marker to the Python worker. Every declared split output needs exactly one matching archive newer than that marker. Every selected target must resolve inside the served directory. A stale, missing, ambiguous or invalid output blocks the entire invocation of `repo-add`. |
| `repo:clean` | Resolve actual outputs from each recipe's `.SRCINFO` or a successful `makepkg --printsrcinfo`. Compare the complete catalog with published names. Preview lists sorted stale names. Apply passes those names and the explicit database to `repo-remove`, with lock support probed through help. A missing database is a no-op. A missing, empty or failed catalog cannot authorize removal. |
| `repo:prune` | Require a nonempty index, one valid filename per member, and unique package names and archive filenames. Protect the indexed filenames, each in-repository symlink hop and backing file, and their adjacent signatures and signature chains. Native `paccache -d -v` supplies retention candidates using the requested count and optional access age. Python validates the output, inspects candidate identities, filters protected names and deduplicates the removal plan. Default apply, quiet and preview retain their public meanings. |
| `repo:refresh-sync` | Resolve the effective host DBPath with `pacman-conf DBPath`. Invalidate exactly the configured name's `.db`, `.db.sig`, `.files` and `.files.sig` under its validated sync directory. Run privileged `pacman -Sy --noconfirm` only after invalidation succeeds. A refresh failure is reported even if invalidation already succeeded. |

### Approved differences from the Bash reference

1. Each database member must independently supply complete fields. Aggregate counts across members can conceal a missing record. Tests also inject a failed producer after a complete-looking archive.
2. Standalone update checks the entire nonempty plan before provisioning. The frozen empty-apply case now exits with failure and leaves the missing directory absent. Preview has no provisioning or publication side effects.
3. Prune checks native retention output through its summary and final status. Missing entries, duplicate candidates, unsafe paths, inconsistent counts or signature lists, ambiguous nested matches and native diagnostics abort the batch.
4. Prune pins candidate identities and the repository directory. Replacement or disappearance detected during execution stops further deletion. Barrier tests replace a pathname during capture, switch a repository symlink, and recreate a candidate after the first actual unlink.
5. Recovery preserves captured entries when identity or destination is uncertain. The tests check the saved bytes, diagnostic paths and competing entries. Earlier completed deletions remain effective.
6. An unreadable or unreliable unindexed archive now fails the **whole** prune inspection. Preview and apply name the failed archive. Tests place an unreadable or corrupt archive beside a valid orphan, retention candidate and signature, and inject malformed, partial and warning-producing native reads. Inspection failure preserves the complete fixture.

### Recovery and cooperating locks

Prune opens the physical repository directory and captures the planned entries
in a private mode-0700 directory on the same filesystem. It verifies captured
identities before unlinking. On failure it attempts to link each verified
remaining entry back to an empty original name without overwriting a competing
entry. If it cannot restore safely, stderr gives the retained path. After a
hard interruption, inspect `.prune-*/` in the physical repository.

Stop competing writers before recovery. Preserve the capture, compare its
original basenames, package identities and signatures with the current index
and any replacement at the destination. Restore verified entries to vacant
names. Recover any already deleted bytes from a known backup. Run prune in
preview before resuming maintenance. After a failed host refresh, correct the
reported configuration or native failure and retry the host refresh. A code
rollback uses signed reverts in reverse dependency order. Recover repository
and cache state separately.

The approved environment prerequisite applies to `repo:update`, `repo:clean`,
`repo:prune` and hence `repo:maintain`. Explicitly provision the existing
toolkit environment using `mise run py:sync`. The first maintenance child checks
readiness before it can mutate. A missing or stale environment, incompatible
native fingerprint, or busy checkout produces an actionable failure.
`repo:create`, `repo:config` and `repo:refresh-sync` use isolated distro Python.
Workers resolve imports relative to the trusted toolkit and take the existing
shared checkout lease through their final native invocation.

The outer mise resource lock spans all four children, including the final
host refresh. Independent consumers sharing any repository, chroot or host
state must use the same lock identity and mise lock domain, including when
paths are symlink aliases. A disjoint consumer with a separate identity ran
while a same-identity consumer waited. The checkout lease spans each managed
worker. Between children, environment replacement can acquire the checkout
lease. The next managed worker repeats readiness checks and stops the sequence
on failure. Previous successful stages retain their effects. The resource
lock coordinates participating processes. An external writer with equivalent
filesystem access can bypass it, including access to a private capture.

### Independent qualification and measurements

Commit `c5c2ae33` preserved the original repository workers and recorded
18 cases before cutover. Both implementations ran against separate disposable
fixtures. Seventeen cases matched on stdout, stderr, status, native arguments
and working directory, and resulting bytes, modes and links. The eighteenth
verified the approved empty-apply change. All 21 task metadata and help
comparisons passed across root, package and independent-consumer scopes.

The [repository tests](../tests/packaging-python/test_repo_contract.py)
compare 17 cases with the [expected results](../tests/fixtures/phase7-repo/observations.json),
including batched archive queries. A separate test checks that applying an
empty update fails without creating the repository or invoking native commands.
Git history preserves the [original workers and qualification metadata](https://github.com/OpenArsenal/Packages/tree/c5c2ae33da78744077bb6d3c5f0ca5e4dafcec0b/tests/fixtures/phase7-repo).

Offline, unprivileged native runs passed **422 tests on Arch** (238.11 s) and
**422 on CachyOS** (228.03 s). Both used distro CPython 3.14.10, pyalpm 0.12.0,
distinct libalpm builds and native paccache 1.13.1. The signed-publication
fixture generated a disposable key, embedded detached signatures using
repo-add, removed the stale database entry with repo-remove, and verified the
package signatures. Failure injection uses guarded commands for privileged
cache updates. Both runs exercised the actual Phase 6 kernel write-denial
tests, passed Ruff lint and formatting, and verified both dependency-file
digests. Qualification used disposable repositories, databases and trust
directories.

The guarded clean checkout at `e5efdfa0` passed 72 shared Bats tests, eight
contract unit tests and 16 package Bats tests. It checked 153 recipes, 166
local source checksums, 22 install hook references and 33 launchers. The
checkout stayed clean, the toolkit environment remained absent, and the
host-command guard recorded zero calls.

ShellCheck, Bash syntax, actionlint and the CI Python 3.11 syntax check
passed. Both mise 2026.11.14 and 2026.12.0 validated 30 root tasks and 32
package-scope tasks. The pinned uv 0.13.10 verified the lockfile offline.
Final Ponytail Review followed the native callers and capture recovery
through the full diff. It identified the replacement window after the
first unlink, now covered by a synchronized regression in `29429ccc`.

Hosted Arch CI subsequently reproduced a same-timestamp directory change
after the first unlink. Before each destructive unlink, prune now also reads
the live directory through its pinned descriptor and checks every captured
name for reappearance. This costs one directory listing per unlink during
apply. The regression recreates a later signature while the directory clock
stays on one tick. Prune stops before deleting the next archive, restores its
bytes and retains the captured signature alongside the competing live entry.

Five untraced runs per implementation and case alternated execution order
using fresh contract fixtures on CachyOS. Elapsed time includes process
startup and environment readiness. A separate trace counted successful
program executions. The last column counts calls at the indicated tool
boundaries, including fixture replacements for system commands.

| Fixture | Bash median, ms | Python median, ms | Executions, Bash → Python | Selected tool calls, Bash → Python |
| --- | ---: | ---: | ---: | --- |
| Create existing directory | 4.75 | 59.50 | 3 → 2 | None |
| Host refresh | 148.27 | 137.21 | 10 → 7 | Both used pacman-conf ×1, sudo ×2, rm ×1, pacman ×1 |
| Update preview | 68.59 | 332.91 | 13 → 8 | pacman 2 → 2, sort 2 → 1, bsdtar 0 → 1 |
| Clean preview | 37.80 | 479.84 | 10 → 5 | sort 2 → 0, bsdtar 2 → 1 |
| Prune preview | 327.41 | 933.21 | 11 → 7 | paccache 1 → 1, pacman 1 → 1, bsdtar 2 → 1, rm 1 → 0 |

Every fixture used fewer executions. Four of the five had higher median
elapsed time. These small fixtures measure task startup alongside useful work.

### Retirement, licensing and Phase 8

The production diff under `.mise/lib`, `.mise/tasks` and `.mise/scripts`
adds 974 lines and removes 1,009, for **35 fewer lines** after the hosted CI
correction (32 fewer at the original qualified head). Counting a task
language change as a complete replacement gives 961 Bash lines removed and
8 added (1,611 → 658), and 978 Python lines added and 60 removed
(4,133 → 5,051). Test oracles and qualification code are excluded.

No production callers remain for `repo.sh`, `repo/{config,inspect,update}.sh`
or `pkg/metadata.sh`. Frozen callers and their source dependencies live
under tests. Remaining Bash in the counted production directories consists of
the three chroot tasks and `chroot.sh`, the two build tasks and plan task,
`pkg.sh` and its build/list/planner helpers, the planner environment bridge,
shared `task.sh` and the Bats library installer. Build calls the private
Python publication operation and the host refresh entrypoint. Chroot setup
calls the repository configuration formatter.

The new Python modules, entrypoints and tests carry scoped GPL-3.0-or-later
notices. Package-specific files, upstream licenses, the Phase 6 trust adapter,
`pyproject.toml` and `uv.lock` are unchanged. Contributor distribution
rights require maintainer confirmation before publication.
[Toolkit licensing scope](packaging-toolkit-license.md).

Phase 8 requires a reviewed and merged Phase 7 baseline, a separate branch
and thread, and frozen build/chroot references. Carry forward the checked
planner frame, marker and split-output contract, native publication order,
separate host/chroot configuration, trust checks, locks, recovery and
disposable native qualification.

## Phase 8 implementation and qualification

The six task contracts are frozen at signed reference commit `7b753a0b`. The
three chroot tasks now dispatch to the distro-Python implementation in
`.mise/lib/chroot.py`. An export of signed chroot commit `15f8e9d7` passed all
26 reference and candidate chroot replay and task metadata checks. The three
package tasks validate their inputs before
entering the toolkit environment. The worker consumes the completed planner
tuple directly, calls Phase 7's fresh-output publisher once per recipe, and
refreshes the host after all planned recipes have published. Native mise still
holds the consumer's packaging lock across nested setup, build and refresh.
[Reference observations, caller inventory and rollback](phase8-build-chroot.md)

The approved shared environment lease now spans the native build. In the
paused-build regression a competing rebuild reports busy and preserves the
venv inode, stamp and sentinel. A second mise invocation times out on the
resource lock. Rebuild succeeds after native success, failure and SIGTERM.
The success path includes nested provisioning, both publications and final
refresh. The checked NUL frame, planner environment bridge and their shell
callers are retired from production. The Phase 8 qualification used frozen
Bash references and a Bats installer.

Qualification includes replay of both source trees, separate streams and exit
status, a stale split archive, partial publication, confirmation through a
terminal, and fail-closed deletion checks. The candidate passed all 490 Python cases on both Arch and CachyOS,
including the kernel write-protection tests and real repository signing and
publication. The guarded run passed all 72 toolkit and 16 package Bats cases. The full
devtools gate remains open. In a rootless namespace pacstrap could not mount
the device filesystem. In disposable systemd containers on both distributions,
the plan selected dependency then consumer and provisioning reached pacstrap.
Even with freshly initialized distro keyrings, GPGME reported
`Inappropriate ioctl for device` and pacman rejected the bootstrap transaction.
Both invocations exited 1 before makechrootpkg or publication. A repeat on
Arch with a controlling terminal also exited 1 during bootstrap signature
verification, with GPGME reporting `System error w/o errno`. A separate
GPGME trace placed the noninteractive error in `_gpgme_io_spawn` while
waiting for its child during `gpgme_op_verify`. A successful
native build, update and destruction still need qualification on that path.

The five baseline prune race failures on Btrfs have a reproduced cause and a
focused fix tested in a disposable copy. Deployment qualification of the
repair remains open. [Phase 7 recovery investigation](phase7-prune-recovery.md)

## Phase 9 cutover and qualification

Pinned inclusion is the supported way for a second checkout to use the toolkit.
Extraction is deferred. The signed tested implementation is
`256bf1530051ea657f3bdb546c6532bedd0c60cd`; it includes the local-only
`d2523add` empty-URL fix to the native probe. Installing only uv no longer
runs the Bats installer. At this checkpoint the shared test task provisioned
the pinned libraries before Bats. Installed selection now accepts an empty optional
URL and still preserves the saved file and its mode on malformed metadata.

The independent Arch consumer built and published the dependency and the
consumer, then refreshed its private sync database once. Both 22-case
consumer replays passed (mise 2026.11.14 and 2026.12.3), including both
`ollama-cuda12` outcomes. Arch and CachyOS each passed 504 native tests
offline with the CI namespace launcher. Guarded Bats (88 cases), package
contracts, and static checks passed. No production resources were used.

Roll back the two implementation commits independently with signed reverts.
Keep `d2523add` when rolling back to the audited pin and recover selection or
publication state separately from Git. The [caller inventory, exact commands,
archive checks, and rollback detail](phase9-consumer-compatibility.md) record
the limits of the qualification. A deployed consumer's signing policy and
a real CachyOS devtools build were not part of this second-consumer run.

## Architectural decisions

- **Functional Core, Imperative Shell.** Keep package facts, policy inputs, decisions, and errors explicit. Use typed functions with deterministic outputs and immutable values where practical. The imperative shell owns the CLI, filesystem, subprocesses, network, package database reads, logging, and exit status. Pass snapshots into the core. Inject an explicit version comparator when the core needs one so tests can supply their own; the Arch adapter uses `pyalpm.vercmp`. Avoid global mutable state, inheritance, and unnecessary objects or frameworks.
- **Toolz and `toolz.curried` are intentional.** Use `pipe` and `compose` for readable stages, `groupby` for provider or recipe indexes, `unique` for stable deduplication after explicit ordering, and `valmap`/`keymap` for clear value/key transformations. Use `curry` for reusable policy binding and `frequencies` only where counts explain a decision or diagnostic. Prefer ordinary loops for graph traversal or error reporting when clearer. Use `itertools`, `functools`, and the standard library where they fit. Do not add `cytoolz` without profiling.
- **Native Arch reads.** Use `pacman-conf` for effective pacman configuration, including Includes, RootDir, DBPath, and configured repository names/order. Honor any explicit configuration path consistently. Evaluate pycman's configuration facilities only where they simplify setting up pyalpm without changing effective pacman semantics. Use pyalpm read-only for local and sync metadata, native version comparison, applicable satisfier checks, and archive metadata where it matches the existing command. No database updates, package transactions, or audit-time writes through libalpm.
- **Native Arch writes and validation.** Keep `makepkg`, `makechrootpkg`, `pkgctl`, `repo-add`, `repo-remove`, `paccache`, `pacman`, and other native utilities in charge of builds, signing, checksum validation, and mutations. Keep trust checks, argument/target validation, locks, previews, and recovery. Do not reimplement a package manager or relax signature policy. The current `Optional TrustAll` default is for the configured local workflow and is not suitable for untrusted repositories.
- **Runtime and tooling.** mise manages pinned uv and task orchestration. uv manages the toolkit environment and locked dependencies on distro CPython. Use the pinned source build of pyalpm against system libalpm. See the Phase 2 handoff for the qualified ABI, native inputs, recovery, and scoped GPL terms. Do not add a second interpreter or dependency manager.
- **Repository independence.** Keep current task names, aliases, arguments, environment, working-directory behavior, dependencies, exit codes, and outputs. Keep OpenArsenal defaults in repository configuration, not in generic task logic. Accept explicit configuration and paths so the same tasks can work in another repository. Evaluate extraction only after a second consumer works without a fork. Do not build a multi-repository framework in advance.

### Proposed boundaries

Keep `.mise/config.toml`, the thin file tasks, and `packages/mise.toml` for orchestration, scopes, locks, confirmation, and arguments. Put implementations under `.mise/lib/` by domain. Import relative to trusted toolkit code and do not set global `PYTHONPATH`. Move existing `.mise/scripts/` implementations only as their owning phases are approved, then remove that directory once remaining callers are gone or exceptions documented. Don't create empty modules or a general utility package. Use equivalence tests before extracting shared behavior.

## Audit findings and Phase 0 fixes

| Finding | Severity at audit | Resolution or next gate |
| --- | --- | --- |
| Syntax/lint failures could be missed in CI. Clean checkout exposed two ignored Windscribe install hooks required by the recipes. | High | Fixed pipeline failure propagation in [CI](../.github/workflows/tests.yml). Tracked both checksum-pinned hooks with exact exceptions in [packages/.gitignore](../packages/.gitignore). |
| Chroot deletion and pacman sync refresh used privileged paths. Repository preview could provision state. | High | Confined destructive targets to validated paths, resolved effective DBPath, propagated failures, and kept previews read-only. See [chroot operations](../.mise/lib/chroot.py), [repository publication](../.mise/lib/repo/publication.py), and [safe-operations tests](../tests/bats/safe-operations.bats). |
| Selection and metadata scans could accept partial results, mishandle selection arguments, or discover invalid input after work began. | High | Reject incomplete scans and metadata, validate selections up front, preserve argument boundaries and saved selection files, and plan before privileged setup. See [request-file reader](../.mise/lib/pkg/request_file.py), [pkg/update](../.mise/tasks/pkg/update), and [file-scan tests](../tests/bats/file-scans.bats). |
| Forced imports and recipe/codec updates could lose originals on a failed replacement or interrupted rollback. | High | Stage and validate replacements first, recover originals or retain and report recovery copies, including both codec files when necessary. See [aur/import](../.mise/tasks/aur/import), [pkg/update.sh](../.mise/lib/pkg/update.sh), and [codec-sync tests](../tests/bats/codec-sync.bats). |
| Publication, reconciliation, and pruning could operate on malformed or incomplete archive/index data. Symlink targets needed protection. | High | Validate complete plans before mutation, propagate scan/tool failures, refuse unsafe or inconsistent archive/index state, honor a symlinked repo root, and protect indexed archives/targets. See [published records](../.mise/lib/repo/records.py), [repo/prune](../.mise/tasks/repo/prune), and [repo maintenance tests](../tests/bats/repo-maintenance.bats). |
| Installed version checks could write or report uncertainty as freshness, and upstream diagnostic output could leak. | High | Make checks read-only, validate state paths, redact untrusted source output, and fail strict checks on unknown results. See [check-installed](../.mise/tasks/check-installed) and [package metadata tests](../tests/bats/package-metadata.bats). |
| Comparison errors could affect planning, and tests could pick up the host sync database. | High | Fail closed on malformed comparisons and isolate fixtures from host database state. See [resolver.sh](../.mise/lib/pkg/resolver.sh) and [build planning tests](../tests/bats/build-planning.bats). |
| Concurrent cooperating mutators could interleave reads and writes. | High | Use one mise lock for coupled state, including the full `repo:maintain` sequence. See [mise config](../.mise/config.toml) and the cross-invocation test in [repo maintenance](../tests/bats/repo-maintenance.bats). |
| Repeated provider, archive, and selection transformations in Bash are hard to test independently. Repeated `pacman -Q/-Si/-Qi/-Sl/-Qp` and `vercmp` calls mix output parsing with policy. | Medium | Consolidate only confirmed equivalent call sites in Phase 1. Put structured reads and pure selection or planning behind small boundaries in later phases. Keep `.SRCINFO` for recipe metadata, not a hand parser for executable PKGBUILDs. |

## Migration phases and acceptance criteria

| Phase | Scope and task decision | Acceptance gate |
| --- | --- | --- |
| **0 — Safety** | Complete on `main`. No uv, Toolz, pyalpm, or new planner was introduced. | All approved patches present. Clean-checkout package contracts and both CI jobs pass. |
| **1 — Consolidate** | **CONSOLIDATE** duplicated Bash only where both callers use the same contract. Inspect catalog/selection discovery, metadata lookup, and archive inspection for proven overlap first. **KEEP** native mise locks, dependencies, confirmation, and orchestration. Do not pre-build a Python utility layer or fold distinct phases into Phase 1. | List original call sites and prove equivalent inputs, failure semantics, and output/order. Delete the duplicate, preserve each public interface, and add or retain a focused regression for every meaningful behavior. |
| **2 — Native Python environment** | **KEEP** Bash entrypoints. Pin mise-managed uv, build locked pyalpm with distro CPython and libalpm, and add read-only diagnostics and native fixture checks. | The same lock provisions on Arch and CachyOS, cold native recovery works, and the Bash regression suite stays green. No planner change. |
| **3 — Dependency planner** | **MIGRATE** planning behind `pkg:plan`, `pkg:build`, and `pkg:build-selected`. **KEEP** native build, chroot, and publication steps. Index candidates and explicit provider tiers with `groupby` and stable `unique`; use `pipe` for staged input normalization and native comparison/satisfaction at the Arch boundary. | Verify runtime, locking, and GPL gates. For identical snapshots, compare Bash and Python plans, status, and observable diagnostics. Cover epoch/pkgver/pkgrel, architecture-qualified and split metadata, versioned/unversioned aliases, force-selected providers, old and planned replacements, missing dependencies, cycles, and deterministic tie order. Preview or comparison runs must not build or publish. |
| **4 — Installed and metadata consumers** | **EVALUATE MIGRATE** `pkg:select-installed`, `check-installed`, and shared metadata reads. Query local and sync metadata via pyalpm instead of parsing pacman stdout. Use `groupby` for output-to-recipe mapping and `pipe`/`valmap` for filtering and comparison. **KEEP** existing upstream check tools. | Preserve exact repository and packager matching, ambiguous and missing output policy, Git commit versus version handling, strict status and redaction, and atomic selection writes. Test custom repositories, config Includes, RootDir, and DBPath. |
| **5A — Python entrypoints and setup** | Direct file tasks for `doctor` and `py:*`. Move the readiness probe into `.mise/lib/`. Check existing environments, and rebuild only on explicit request with backup and checkout-scoped exclusion. | Run at mise 2026.11.14. Verify direct and included entrypoints, nested tasks and local overrides, foreign environments, native readiness, interrupted rebuild recovery, and concurrent exclusion. |
| **5B — Installed workflows and small tasks** | Completed the checker, installed selection, cleaner and repository formatter cutovers under `.mise/lib/`. See the [Phase 5B handoff](#phase-5b-handoff--installed-workflows-and-small-tasks). Keep native boundaries where they still provide needed completeness or behavior. | Preserve corrected descriptor safety, valid ordering and selection publication, nvchecker subprocess/signal contracts, and flags. Remove each obsolete production shell implementation after independent parity. |
| **6 — Recipes, codecs and AUR imports** | Move `pkg:update`, shared codec logic, and `aur:import` policy and recovery to Python. Let `nvchecker`, `pkgctl`, `makepkg`, checksum tools, and Git do their jobs. | Diff expected `PKGBUILD` and `.SRCINFO` outputs. Inject stage, validation, rename, and rollback failures. Preserve originals or recovery paths and preserve modes. |
| **7 — Repository reads and maintenance** | Five Python repository tasks, one checked published-record reader, native writes and declarative maintenance. | See the [Phase 7 handoff](#phase-7-handoff--python-repository-inspection-and-maintenance) for parity, safety corrections, recovery, native qualification and measured costs. |
| **8 — Chroots and builds** | Move chroot/configuration and build orchestration to Python. Move planner internals under `.mise/lib/` when build callers cut over. Leave distro chroot, package manager, build and signing responsibilities with native commands. | Test no-work and read-only previews, after-plan setup, cancellation, failure propagation, path confinement, publication ordering, native invocation, and resource locking. |
| **9 — Bash retirement and shared distribution** | Retire the last substantive toolkit-owned Bash and obsolete bridges. Keep verified package and test exceptions. Qualify versioned toolkit inclusion against a second independent consumer before proposing a separate distribution. Do not publish venvs. | Clean consumer checkouts load a pinned toolkit without forks or global environment changes. Verify deployment and rollback, trust and locking, interpreter compatibility, and distribution rights. |

Do not replace repository-specific precedence with libalpm's defaults. The Bash comparison baseline in [resolver.sh](../.mise/lib/pkg/resolver.sh) distinguishes real recipe/output identities from `provides` aliases, honors compatible forced providers, and recomputes constraints against planned replacements. Preserve compatible dependency edges and deterministic order even when several providers are available. Keep range comparisons and native Arch semantics instead of treating package versions like SemVer.

## Tests, review, and rollback

- Preserve all Bats suites and package contracts. Keep Ubuntu CI for mocks and pure logic. Extend the existing pytest and Hypothesis setup to cover provider choice, metadata transforms, and dependency graph invariants when the Python core is approved. Use Ruff for Python lint and format; use modern annotations and evaluate a static type checker before requiring it. Avoid new test/tool dependencies until their scope is justified.
- Run Bash/Python parity tests on the same fixtures before replacing a task. Compare stdout/stderr, exact status, task flags and environment, ordering, and filesystem effects. Use isolated temporary repos and databases, mock privileged/destructive operations, inject failures, and confirm dry runs have no side effects. An approved read-only Arch/CachyOS validation must prove binding/interpreter/config compatibility; fixture CI alone cannot prove builds, artifact signatures, or production behavior.
- Phase gate: run `mise run test:all`, `mise run lint:shell`, `mise tasks validate` at root and from `packages/`, and `git diff --check`. Run the applicable language and parity checks. Review the whole phase diff against connected code with Ponytail Review. Keep signed Conventional Commits atomic and independently reversible. Report validation and unresolved risks and stop for approval after every phase. No push, merge, history rewrite, or host mutation without authority.
- Keep `main` as the safety baseline. For a cutover, keep the proven Bash implementation until parity is accepted, without a silent runtime fallback. Revert the affected phase commit(s) or restore the prior task entrypoint if a regression appears. A Git revert cannot recover external state. For failed file replacements, stop other writers, inspect the reported recovery paths, and restore a matching pair before retrying.

### Remaining limits

- The mise lock covers cooperating invocations using the same maintenance user and `MISE_STATE_DIR`. Direct scripts, other users or hosts, and manual native writers do not participate. The standalone Edge updater is outside this safety change.
- Recipe pair replacement is recoverable, not crash-atomic. No live production repository or chroot was exercised as part of Phase 0. Production package-signature and distribution validation, future Python/libalpm ABIs, and shared-toolkit extraction remain future gates.
- Until a migration is approved, Bash is the behavior reference. The expected gains are easier-to-test policy, fewer process launches and less output parsing, and clearer adapter errors. Measure performance before claiming gains or expanding scope.
