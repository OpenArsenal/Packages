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

### Phase 2 prerequisites

- Obtain approval before implementing the planner. Retain the Bash task
  behavior, diagnostics, provider precedence, and fixture outputs as the
  parity baseline.
- Verify mise-managed uv and a locked environment on Arch and CachyOS, including
  system interpreter and libalpm compatibility, effective config reads through
  `pacman-conf`, pyalpm imports and comparisons, and isolated read-only fixtures.
  Review pyalpm's GPL terms before distribution or extraction.
- Preserve the native build and publication shell, after-plan setup order,
  confirmed lock boundaries, and no-write previews when switching the planner.

## Architectural decisions

- **Functional Core, Imperative Shell.** Keep package facts, policy inputs, decisions, and errors explicit. Use typed functions with deterministic outputs and immutable values where practical. The imperative shell owns the CLI, filesystem, subprocesses, network, package database reads, logging, and exit status. Pass snapshots into the core. Inject an explicit version comparator when the core needs one so tests can supply their own; the Arch adapter uses `pyalpm.vercmp`. Avoid global mutable state, inheritance, and unnecessary objects or frameworks.
- **Toolz and `toolz.curried` are intentional.** Use `pipe` and `compose` for readable stages, `groupby` for provider or recipe indexes, `unique` for stable deduplication after explicit ordering, and `valmap`/`keymap` for clear value/key transformations. Use `curry` for reusable policy binding and `frequencies` only where counts explain a decision or diagnostic. Prefer ordinary loops for graph traversal or error reporting when clearer. Use `itertools`, `functools`, and the standard library where they fit. Do not add `cytoolz` without profiling.
- **Native Arch reads.** Use `pacman-conf` for effective pacman configuration, including Includes, RootDir, DBPath, and configured repository names/order. Honor any explicit configuration path consistently. Evaluate pycman's configuration facilities only where they simplify setting up pyalpm without changing effective pacman semantics. Use pyalpm read-only for local and sync metadata, native version comparison, applicable satisfier checks, and archive metadata where it matches the existing command. No database updates, package transactions, or audit-time writes through libalpm.
- **Native Arch writes and validation.** Keep `makepkg`, `makechrootpkg`, `pkgctl`, `repo-add`, `repo-remove`, `paccache`, `pacman`, and other native utilities in charge of builds, signing, checksum validation, and mutations. Keep trust checks, argument/target validation, locks, previews, and recovery. Do not reimplement a package manager or relax signature policy. The current `Optional TrustAll` default is for the configured local workflow and is not suitable for untrusted repositories.
- **Runtime and tooling.** mise installs and manages `uv` and owns task orchestration and dev tooling. Use uv for the Python environment, dependencies, and committed lockfile. Toolz and pyalpm are approved runtime dependencies. Prefer official Arch-packaged dependencies when compatible with the reproducible uv setup. Evaluate the system Python as the base interpreter because pyalpm must match Python and libalpm. Verify import, effective-config reads, and version comparison on Arch and CachyOS before choosing how uv exposes or builds the binding. Document locked setup and upgrades, and add checks to the existing `doctor`. Do not add a redundant Python distribution or another dependency manager. Check pyalpm's GPL terms and implications for linking and distributing the toolkit, especially before extraction. This repository does not currently declare a top-level license.
- **Repository independence.** Keep current task names, aliases, arguments, environment, working-directory behavior, dependencies, exit codes, and outputs. Keep OpenArsenal defaults in repository configuration, not in generic task logic. Accept explicit configuration and paths so the same tasks can work in another repository. Evaluate extraction only after a second consumer works without a fork. Do not build a multi-repository framework in advance.

### Proposed boundaries

Keep `.mise/config.toml`, file tasks under `.mise/tasks/`, and `packages/mise.toml` for orchestration, scopes, dependencies, locks, confirmation, and argument declarations. Use one small Python module for the planner and one Arch read adapter when Phase 2 earns them. Keep the task CLI at the existing script boundary (see `.mise/scripts/`), and keep the uv project and lockfile at the project root unless real tooling constraints require another layout. Add modules for installed selection, recipe changes, or repo planning only when their own migration is approved. No shared utility package until call sites demonstrate the same contract.

## Audit findings and Phase 0 fixes

| Finding | Severity at audit | Resolution or next gate |
| --- | --- | --- |
| Syntax/lint failures could be missed in CI. Clean checkout exposed two ignored Windscribe install hooks required by the recipes. | High | Fixed pipeline failure propagation in [CI](../.github/workflows/tests.yml). Tracked both checksum-pinned hooks with exact exceptions in [packages/.gitignore](../packages/.gitignore). |
| Chroot deletion and pacman sync refresh used privileged paths. Repository preview could provision state. | High | Confined destructive targets to validated paths, resolved effective DBPath, propagated failures, and kept previews read-only. See [chroot.sh](../.mise/lib/chroot.sh), [repo/update.sh](../.mise/lib/repo/update.sh), and [safe-operations tests](../tests/bats/safe-operations.bats). |
| Selection and metadata scans could accept partial results, mishandle selection arguments, or discover invalid input after work began. | High | Reject incomplete scans and metadata, validate selections up front, preserve argument boundaries and saved selection files, and plan before privileged setup. See [pkg/list.sh](../.mise/lib/pkg/list.sh), [pkg/update](../.mise/tasks/pkg/update), and [file-scan tests](../tests/bats/file-scans.bats). |
| Forced imports and recipe/codec updates could lose originals on a failed replacement or interrupted rollback. | High | Stage and validate replacements first, recover originals or retain and report recovery copies, including both codec files when necessary. See [aur/import](../.mise/tasks/aur/import), [pkg/update.sh](../.mise/lib/pkg/update.sh), and [codec-sync tests](../tests/bats/codec-sync.bats). |
| Publication, reconciliation, and pruning could operate on malformed or incomplete archive/index data. Symlink targets needed protection. | High | Validate complete plans before mutation, propagate scan/tool failures, refuse unsafe or inconsistent archive/index state, honor a symlinked repo root, and protect indexed archives/targets. See [repo/inspect.sh](../.mise/lib/repo/inspect.sh), [repo/prune](../.mise/tasks/repo/prune), and [repo maintenance tests](../tests/bats/repo-maintenance.bats). |
| Installed version checks could write or report uncertainty as freshness, and upstream diagnostic output could leak. | High | Make checks read-only, validate state paths, redact untrusted source output, and fail strict checks on unknown results. See [check-installed](../.mise/tasks/check-installed) and [package metadata tests](../tests/bats/package-metadata.bats). |
| Comparison errors could affect planning, and tests could pick up the host sync database. | High | Fail closed on malformed comparisons and isolate fixtures from host database state. See [resolver.sh](../.mise/lib/pkg/resolver.sh) and [build planning tests](../tests/bats/build-planning.bats). |
| Concurrent cooperating mutators could interleave reads and writes. | High | Use one mise lock for coupled state, including the full `repo:maintain` sequence. See [mise config](../.mise/config.toml) and the cross-invocation test in [repo maintenance](../tests/bats/repo-maintenance.bats). |
| Repeated provider, archive, and selection transformations in Bash are hard to test independently. Repeated `pacman -Q/-Si/-Qi/-Sl/-Qp` and `vercmp` calls mix output parsing with policy. | Medium | Consolidate only confirmed equivalent call sites in Phase 1. Put structured reads and pure selection or planning behind small boundaries in later phases. Keep `.SRCINFO` for recipe metadata, not a hand parser for executable PKGBUILDs. |

## Migration phases and acceptance criteria

| Phase | Scope and task decision | Acceptance gate |
| --- | --- | --- |
| **0 — Safety** | Complete on `main`. No uv, Toolz, pyalpm, or new planner was introduced. | All approved patches present. Clean-checkout package contracts and both CI jobs pass. |
| **1 — Consolidate** | **CONSOLIDATE** duplicated Bash only where both callers use the same contract. Inspect catalog/selection discovery, metadata lookup, and archive inspection for proven overlap first. **KEEP** native mise locks, dependencies, confirmation, and orchestration. Do not pre-build a Python utility layer or fold distinct phases into Phase 1. | List original call sites and prove equivalent inputs, failure semantics, and output/order. Delete the duplicate, preserve each public interface, and add or retain a focused regression for every meaningful behavior. |
| **2 — Dependency planner** | **MIGRATE** planning behind `pkg:plan`, `pkg:build`, and `pkg:build-selected`. **KEEP** native build, chroot, and publication steps. Index candidates and explicit provider tiers with `groupby` and stable `unique`; use `pipe` for staged input normalization and native comparison/satisfaction at the Arch boundary. | Verify runtime, locking, and GPL gates. For identical snapshots, compare Bash and Python plans, status, and observable diagnostics. Cover epoch/pkgver/pkgrel, architecture-qualified and split metadata, versioned/unversioned aliases, force-selected providers, old and planned replacements, missing dependencies, cycles, and deterministic tie order. Preview or comparison runs must not build or publish. |
| **3 — Installed and metadata consumers** | **EVALUATE MIGRATE** `pkg:select-installed`, `check-installed`, and shared metadata reads. Query local and sync metadata via pyalpm instead of parsing pacman stdout. Use `groupby` for output-to-recipe mapping and `pipe`/`valmap` for filtering and comparison. **KEEP** existing upstream check tools. | Preserve exact repository and packager matching, ambiguous and missing output policy, Git commit versus version handling, strict status and redaction, and atomic selection writes. Test custom repositories, config Includes, RootDir, and DBPath. |
| **4 — Recipe changes** | **EVALUATE MIGRATE** planning for `pkg:update --apply`, shared codec logic, and recoverable filesystem steps in `aur:import`. Use a pure plan for metadata/version changes, and `tempfile`/explicit file operations at the boundary. **KEEP** `nvchecker`, `pkgctl`, `makepkg`, checksums, and Git recipe policies. | Diff expected `PKGBUILD` and `.SRCINFO` outputs. Inject stage, validation, rename, and rollback failures. Preserve both originals or retain both recovery paths; preserve versions and modes on failures. No import or evaluation of untrusted code outside its approved execution boundary. |
| **5 — Repository inspection** | **EVALUATE MIGRATE** inspection/plans for `repo:update`, `repo:clean`, and `repo:prune`. Benchmark read-only pyalpm for archive/DB facts; group by package and compare versions natively. **KEEP** native repository writes, cache pruning, sync refresh, and the `repo:maintain` chain. **KEEP** `repo:config`, `repo:create`, chroot tasks, `pkg:clean`, and testing tasks in mise/Bash unless a separate concrete problem merits change. | Compare planned mutations, previews, native argv, exit status, and ordering. Reject corrupt DBs, partial scans, mismatched paths, and unsafe symlinks before any write. Test index/link reachability, retention, signing, and lock behavior in fixtures; no production mutations. |

Do not replace repository-specific precedence with libalpm's defaults. The Bash comparison baseline in [resolver.sh](../.mise/lib/pkg/resolver.sh) distinguishes real recipe/output identities from `provides` aliases, honors compatible forced providers, and recomputes constraints against planned replacements. Preserve compatible dependency edges and deterministic order even when several providers are available. Keep range comparisons and native Arch semantics instead of treating package versions like SemVer.

## Tests, review, and rollback

- Preserve all Bats suites and package contracts. Keep Ubuntu CI for mocks and pure logic. Evaluate pytest for the Python core and Hypothesis for version-ordering, provider choice, metadata transforms, and dependency graph invariants. Add Ruff for Python lint and format when Python work starts; use modern annotations and evaluate a static type checker before requiring it. Avoid new test/tool dependencies until their scope is justified.
- Run Bash/Python parity tests on the same fixtures before replacing a task. Compare stdout/stderr, exact status, task flags and environment, ordering, and filesystem effects. Use isolated temporary repos and databases, mock privileged/destructive operations, inject failures, and confirm dry runs have no side effects. An approved read-only Arch/CachyOS validation must prove binding/interpreter/config compatibility; fixture CI alone cannot prove builds, artifact signatures, or production behavior.
- Phase gate: run `mise run test:all`, `mise run lint:shell`, `mise tasks validate` at root and from `packages/`, and `git diff --check`. Run the applicable language and parity checks. Review the whole phase diff against connected code with Ponytail Review. Keep signed Conventional Commits atomic and independently reversible. Report validation and unresolved risks and stop for approval after every phase. No push, merge, history rewrite, or host mutation without authority.
- Keep `main` as the safety baseline. For a cutover, keep the proven Bash implementation until parity is accepted, without a silent runtime fallback. Revert the affected phase commit(s) or restore the prior task entrypoint if a regression appears. A Git revert cannot recover external state. For failed file replacements, stop other writers, inspect the reported recovery paths, and restore a matching pair before retrying.

### Remaining limits

- The mise lock covers cooperating invocations using the same maintenance user and `MISE_STATE_DIR`. Direct scripts, other users or hosts, and manual native writers do not participate. The standalone Edge updater is outside this safety change.
- Recipe pair replacement is recoverable, not crash-atomic. No live production repository or chroot was exercised as part of Phase 0. Signing and distribution validation, CachyOS interpreter/binding compatibility, and shared-toolkit extraction remain future gates.
- Until a migration is approved, Bash is the behavior reference. The expected gains are easier-to-test policy, fewer process launches and less output parsing, and clearer adapter errors. Measure performance before claiming gains or expanding scope.
