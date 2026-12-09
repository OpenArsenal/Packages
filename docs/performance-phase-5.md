# Package update execution · Phase 5

Leave package update execution unchanged. The eight-recipe read-only check
still forks **179** children, almost all below pkgctl. Release application is
a different workload. It stages each recipe, lets pkgctl upgrade it, and
regenerates and validates its metadata before publication. Where release
application has exact dependencies, it also runs independent native pacman
lookups. Those lookups, not the indexes used for fallback, are the expensive
OpenArsenal-owned boundary on the full-database fixture.

## Read-only checks and release application

Wall-clock medians in milliseconds from five samples per cache state. The
process counts are from a separate warm trace.

| Baseline workload | Warm, ms | App-cold, ms | Children | Successful execs |
| --- | ---: | ---: | ---: | ---: |
| Read-only JSON, 8 releases | 1822.738 | 1828.445 | 179 | 117 |
| Apply, 8 releases without exact external dependencies | 5263.348 | 5233.828 | 7,954 | 2,345 |
| Apply, 8 releases with published and local fallbacks | 7374.462 | 7338.602 | 8,150 | 2,657 |
| Apply, 2 releases with signed native hits | 2043.431 | 2029.507 | 2,119 | 720 |
| Apply, 2 releases with full native catalog hits | 7624.572 | 7769.134 | 2,087 | 712 |

| Children by origin | Read-only JSON | No pins | Metadata fallback | Signed hits | Full hits |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mise and worker startup | 4 | 4 | 4 | 4 | 4 |
| pkgctl and its shell helpers, excluding nvchecker | 167 | 630 | 650 | 183 | 203 |
| nvchecker | 8 | 8 | 8 | 2 | 2 |
| Staging | 0 | 64 | 64 | 16 | 16 |
| makepkg and its shell helpers | 0 | 7,248 | 7,256 | 1,814 | 1,814 |
| Native inspection, including pacman-conf and GnuPG | 0 | 0 | 160 | 100 | 48 |
| Published archive helper | 0 | 0 | 8 | 0 | 0 |

The JSON task hands off to a single pkgctl process via exec. Of the 179
children, four are mise/worker startup (including the process that later
execs pkgctl), eight are nvchecker, and 167 are pkgctl's other children.
That last group includes 66 shell forks without exec, 49 grep, 41 jq, eight
vercmp, and three setup/cleanup helpers. Forty-eight grep calls validate
nvchecker configurations (six per recipe). Four jq calls per recipe process
nvchecker output, eight more produce per-recipe JSON, and one assembles the
array. The worker also opens eight TOML files to classify Git checks. That
work does not fork or read either package database. The two packaging
workloads should not use 179 as a common subprocess baseline.

The no-pin apply trace spends 7,248 children below eight
`makepkg --printsrcinfo` calls, including 1,720 grep execs. That is native
recipe metadata generation, not a recipe catalog scan. pkgctl separately
uses nvchecker, shell substitutions, config checks, recipe-edit helpers and a
terminal spinner. Staging the tracked fixtures accounts for 64 children
(16 git and 48 cp). Twenty-four of those copies stage the same three
metadata inputs a second time. Even removing all staging, not just the
redundant copies, would save under 1% on this fixture. The extra `tee` in
all-release `--list-outdated` is an OpenArsenal capture helper, not part of the JSON
handoff or any apply fixture. It preserves separate producer and capture
statuses and is not the source of the historical 179 children.

Removing pkgctl's config processing or substituting a Python parser for
makepkg would move responsibility for upstream checks or generated recipe
metadata into OpenArsenal. A successful pkgctl edit also isn't a reason to
skip regenerating `.SRCINFO`. It can be stale even when pkgctl makes no
version change.

## Metadata reuse

The prototype was **3.9% faster warm and 3.5% faster application-cold**.
That did not justify new invocation state and invalidation logic. The
prototype was faster in every pair, but the fixture deliberately made
every release use both fallbacks. The comparison kept all 16 native
probes and used byte-identical inputs and release outputs.
The recipe-fact reads and published parsing together dropped by about
155 ms in the instrumented replays. Unchanged stages also varied, so
the full wall-clock difference should not be attributed to those two
operations alone.

| Eight-recipe fallback fixture | Baseline | Metadata prototype |
| --- | ---: | ---: |
| Warm wall time, ms | 7374.462 | 7086.585 |
| App-cold wall time, ms | 7338.602 | 7079.117 |
| Recipe facts reads, including staged candidates | 1,248 | 171 |
| Time in recipe facts reads, ms | 146.9 | 21.5 |
| Candidate index builds | 8 | 8 |
| Time in candidate index builds, ms | 5.2 | 5.5 |
| Published index parses | 8 | 1 |
| Time in published index parses, ms | 33.4 | 4.6 |
| Native probes, local traversals and sync validations (each) | 16 | 16 |
| Native inspection child processes | 160 | 160 |
| Published archive child processes | 8 | 1 |
| All traced children | 8,150 | 8,204 |

Stage-call counts and times come from three instrumented replays. The
wall-clock samples were not instrumented. The trace totals include spinner
variation, so the difference is not a deterministic process saving beyond
the seven published archive helpers eliminated.

The disposable prototype built the fallback recipe facts and published
versions lazily. After each successful publish it re-read just the changed
recipe and invalidated the derived candidate index. The next lookup
rebuilt that index from the retained facts in the existing toolz order.
This exercised invalidation on every successful release. Each release
after the first requires the *new* version of the previous recipe, so a
stale catalog would defer it. The published index has no in-command writer.
The experiment held the detached published archive fixed and did not add
checks for external changes, so its timing is optimistic for production.
The published alias and the local fallback still used pyalpm version
comparison, and all exact requests still reached the native probe first.

## Native inspection

Counts are per command. Times are cumulative stage medians in milliseconds
from three baseline replays. Mounts are included in namespace setup, and
the other native stages are included in the native probe. The remaining
probe time includes pacman execution and teardown. A dash means the stage
was not reached.

| Stage | Read-only JSON | No pins | Metadata fallback | Signed hits | Full hits |
| --- | ---: | ---: | ---: | ---: | ---: |
| OpenArsenal TOML classification | 0.3 (8) | 0.3 (8) | 0.3 (8) | 0.1 (2) | 0.1 (2) |
| Release staging | — | 36.6 (8) | 36.8 (8) | 9.3 (2) | 9.3 (2) |
| Release upgrade (pkgctl) | — | 1767.7 (8) | 1749.5 (8) | 463.6 (2) | 432.4 (2) |
| .SRCINFO generation (makepkg) | — | 3191.6 (8) | 3148.3 (8) | 803.2 (2) | 785.2 (2) |
| Metadata publication | — | 2.9 (8) | 3.3 (8) | 0.8 (2) | 0.8 (2) |
| End-to-end native probe | — | — | 1933.6 (16) | 538.9 (4) | 6176.7 (4) |
| Namespace setup through capability drop | — | — | 1098.3 (16) | 256.1 (4) | 264.4 (4) |
| Mount setup (three commands per call) | — | — | 42.1 (16) | 10.6 (4) | 10.5 (4) |
| Effective pacman config queries | — | — | 423.5 (64) | 134.3 (20) | 135.2 (20) |
| Local database traversal | — | — | 29.0 (16) | 7.7 (4) | 584.9 (4) |
| Sync archive validation | — | — | 64.6 (16) | 16.3 (4) | 5084.2 (8) |
| Private trust preparation | — | — | — | 2.5 (4) | — |

Numbers in parentheses are call counts. The full-catalog case validated
both sync archives four times and traversed the complete local database
four times. Native probes accounted for about 81% of warm wall time.
The signed fixture prepared a new trust home four times and verified the
database signature in each pacman invocation. The small file-backed trust
copy is not an estimate for a distribution keyring or a SQLite/keyboxd
setup.

The updater does not copy the pacman databases as the planner does. Each
target starts a new user, mount, network and PID namespace, bind-mounts
a recursively read-only view, drops capabilities with `setpriv`, checks
local descriptors and sync archive contents, and then asks pacman to select
that target with the effective configuration. When required it prepares a
private trust home and leaves signature verification to pacman. One call
cannot validate just the archive that happens to contain a hit. Damage in
another configured repository can invalidate the inspection.

A read-only bind mount restricts **this process's writes**. It does not pin
the host's configuration, databases or keyring. Keeping the namespace or
memoizing a successful target would still leave an external writer free to
replace an archive, signature, local descriptor or config include between
validation and reuse. It would also change what happens when a later lookup
sees damage. A private GnuPG home can acquire mutable state during
verification, so reusing a warmed copy across otherwise independent queries
is not established to preserve the trust behavior. In two disposable
replays, the same target first resolved successfully and then raised an
inspection error after an atomic replacement of the sync archive or its
required signature. Neither failure was reported as an ordinary miss.

A reuse design would need to bind validation and lookup to the same coherent
inputs, preserve the current response to changes and failures, and give each
lookup native pacman semantics and private writable trust state. Keep the
archive and local-descriptor validators and preserve the UID mapping,
read-only mount, isolated PID/network namespaces and dropped capabilities.
Hashing or copying every input again per target would give back much of the
saving.
Passing many targets to one pacman invocation is not an equivalent
per-target query. An unresolved target can fail the whole transaction, and
transaction target selection does not provide separate results with the
updater's miss/error distinction. A pyalpm satisfier is not a substitute for
that transaction and its diagnostics. No cheaper path with the same
guarantees was validated.

## Fixture and replay

Use the [Phase 0 harness](../tests/performance/baseline.py) and its
[isolated checkout setup](performance-baseline.md) at revision
`07dd51460c9a87ba82a472cc6dcac531292309f9`. The comparison reused the
fixture generator, monotonic timer, two warmups, application cache reset
and strace counters. Use five samples per cache condition and alternate
baseline/prototype order for the metadata comparison. Only the disposable
mise cache/state and Hypothesis storage are reset before application-cold
samples. The filesystem page cache and ready environment are retained.
Trace and instrumented replays are separate from wall-clock samples.

- For the read-only check, use the Phase 0 eight-release `manual` versions.
  Put those names in the disposable selection file and run
  `mise run --skip-tools pkg:update --json --verbose`. Verify all eight
  results are current, with no recipe writes.
- For the no-pin apply baseline, keep the eight recipe names, change each
  manual version from `1.0` to `2.0`, and give each minimal PKGBUILD
  `arch=('any')`, `depends=()` and `package() { :; }`. Stage from a
  throwaway Git index so the path under test is the tracked-recipe path.
  Use `TERM=xterm` with the real pkgctl spinner and run
  `mise run --skip-tools pkg:update --apply --no-update-checksums`.
  Restore the original PKGBUILDs and `.SRCINFO` before every sample.
- For the fallback comparison, copy the 32-record published archive outside
  the sync directory and add `%PROVIDES%` with `published-only=1.0-1` to
  its first descriptor. Point `REPO_DB` to that copy. Add that exact pin to
  each updated recipe and a local exact pin to the previous recipe at
  `2.0-1` (use `bench-040=1.0-1` for the first). Check that every new
  PKGBUILD and `.SRCINFO` was published and that the two variants produce
  the same stdout and recipe bytes.
- For signed native hits, apply only `bench-032` and `bench-033`, each
  depending on `bench-000=1.0-1` and `bench-001=1.0-1`. Sign the fixture's
  sync archive with a disposable Ed25519 key and import the public key and
  ownertrust into the fixture's separate file-backed GnuPG home. Use
  `SigLevel = PackageNever DatabaseRequired` and the fixture's read-only
  pacman wrappers. The `pacman-conf` wrapper also permits `GPGDir`.
- For full native hits, use the same two releases with pins to the exact
  sync versions of `bash` and `python`. Copy `core.db`, `extra.db` and
  the local database into the fixture before timing and configure only
  those two sync repositories with `SigLevel = Never`. The two copied sync
  archives contain 15,622 records and the local database contains 1,766
  package directories. This does not estimate signed full-database cost.

The pacman wrapper permits the worker's explicit `--dbpath` command and
points it at the fixture config. Count children with a separate warm
`strace -f -e trace=%process` replay, excluding threads and the initial
mise process. Use `--decode-pids=pidns` for native ancestry so child IDs
inside the private namespace map to the tracer's process IDs. Count
successful execs separately, including exec handoffs. Attribute each
child once by its process ancestry and executable. The pretty-mode spinner
adds timing-dependent children. Instrument function
entry/exit in the disposable workers to count native traversals, archive
checks, trust preparations and catalog builds and time their boundaries.
That instrumentation never replaces the real package tools.

The host was x86-64 CachyOS on an Intel Core i7-8700K. The fixtures were on
tmpfs and used mise 2026.12.5, CPython 3.14.10, pkgctl/devtools 1.5.3,
nvchecker 2.22, libalpm 16.0.1, pyalpm 0.12.0, toolz 1.2.0,
libarchive 3.8.11, GnuPG 2.4.9, and strace 7.3.
No live repository was updated, and no sources were downloaded or
packages built. The [raw results](performance-phase-5.json) include all
timing samples, process counts and per-stage replays.

## Verification

- `mise run test` passed 72 shared Bats tests, 8 contract unit tests,
  validation of all 155 recipes, and 16 package regressions.
- `mise run py:test` passed all 533 tests in 180.58 s.
- `mise run py:lint` and `mise run lint:shell` both passed.
