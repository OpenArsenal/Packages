# Native planning overhead · Phase 4

Leave the planner unchanged. A fixture-specific filter eliminated **450 of
453** native satisfier calls and all **48** group fallbacks on a full-catalog
plan. That saved 80 ms (3.2%) warm. The application-cold comparison was
noisier, and the two smaller native fixtures did not improve. The filter did
not eliminate a database copy, validation pass or child process. This is too
small a gain on the measured workloads to justify changing how the functional
planner requests native facts.

The existing fast path already skips all host work when local and published
information is sufficient. The first unresolved dependency sends planning
through one private native snapshot. Today the boundary fills it with answers
for every distinct raw requirement in the catalog and selection. An on-demand
implementation would need to keep this same validated snapshot alive across
requests, memoize by the full raw requirement, and keep using pyalpm for native
provider selection and version comparison. The presence of a local candidate
alone does not justify skipping a lookup because native packages take
precedence over unforced local providers. Repeating snapshot setup on each
request would trade a small lookup saving for repeated copies and validation.

## Before and after the experimental filter

All times are wall-clock medians in milliseconds from five samples per
implementation and cache condition. The **restricted** column comes from a
disposable, fixture-aware edit that knows which targets the plan needs. It is
not a shipped implementation.

| Fixture | Warm baseline → restricted | Application-cold baseline → restricted |
| --- | ---: | ---: |
| Mise task discovery | 18.649 → 19.145 | 18.589 → 18.575 |
| Local split output and published dependency | 298.959 → 301.867 | 300.170 → 299.781 |
| Unsigned native chain | 354.820 → 359.726 | 358.308 → 357.894 |
| Signed native chain | 391.334 → 395.797 | 396.974 → 397.623 |
| Full catalog with copied Arch databases | 2480.973 → 2400.916 | 2918.958 → 2650.039 |

All five warm full-catalog pairs favored the filter by 62–148 ms. The
application-cold medians differ by 269 ms (9.2%), but two of five pairs went
the other way and one restricted sample took 18.7 s. An independent baseline
replay immediately before the comparison was 2482.750 ms warm and 2475.143 ms
application-cold. The cold result does not support a stable percentage claim.
All observations, including the outlier, are in the
[raw samples and process counts](performance-phase-4.json).

| Plan fixture | Satisfier calls | Group fallbacks | Published / host archive reads | Host snapshots | Child processes | Successful execs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local and published | 0 → 0 | 0 → 0 | 1 / 0 | 0 | 5 | 8 |
| Unsigned native chain | 13 → 11 | 12 → 11 | 1 / 1 | 1 | 13 | 23 |
| Signed native chain | 13 → 11 | 12 → 11 | 1 / 1 | 1 | 37 | 42 |
| Full catalog | 453 → 3 | 48 → 0 | 1 / 2 | 1 | 16 | 28 |

Single counts were unchanged. Each host snapshot copies the local database
once and reads each configured sync archive once with the strict records
reader. libalpm also reads each copied sync catalog for the same package
name/version inventory check. The signed case additionally copies one
database signature and verifies it using one private trust snapshot.
Process counts come from a separate warm strace replay. They exclude threads
and the starting mise process, but include descendants of pacman and GnuPG.
Execs count image launches, including fixture wrapper handoffs. Mise task
discovery alone launched two children and recorded three execs, including mise.

## Where the time went

Baseline medians in milliseconds from five separate instrumented worker
replays. Readiness is measured separately and includes the child binding probe
and its imports. Worker imports start at worker module loading. Task discovery
in the first table is a separate startup measurement, not a subtraction from
the planning timings. The recipe stage is the residual worker planning time
after subtracting published parsing, native availability and pure resolution.
It includes directory scanning, selection, indexing and 156 recipe reads
(155 catalog entries plus the explicitly selected recipe re-read). The
stages do not sum to command wall time.

| Stage | Local / published | Unsigned chain | Signed chain | Full catalog |
| --- | ---: | ---: | ---: | ---: |
| Environment readiness | 106.4 | 107.6 | 108.6 | 113.7 |
| Worker imports | 63.9 | 65.9 | 66.9 | 73.9 |
| Recipe discovery, parsing and index | 20.8 | 21.6 | 21.4 | 33.4 |
| Published database parsing (32 records) | 4.3 | 4.6 | 4.5 | 5.2 |
| Effective pacman config queries | — | 47.9 | 48.0 | 68.2 |
| Local database copy | — | 3.7 | 3.7 | 332.6 |
| Sync database and signature copies | — | 0.08 | 0.08 | 0.12 | 4.3 |
| Signature and private trust validation | — | — | 36.8 | — |
| Native archive validation | — | 4.2 | 4.4 | 1656.4 |
| libalpm sync catalog materialization | — | 0.11 | 0.11 | 0.11 | 137.2 |
| Native satisfier and group calls | — | 0.017 | 0.016 | 139.0 |
| Pure dependency resolution (all passes) | 0.048 | 0.146 | 0.151 | 0.113 |

The main costs on the tiny fixtures are startup/readiness and launching native
commands. Signing adds about 37 ms on the small controlled keyring. With
15,622 records in the copied sync archives, native integrity inspection
and copying the installed database dominate. The full-catalog profile is
unsigned, so it does not estimate the cost of validating distribution trust
databases or signed archives at that size. The pure planner stayed below 1 ms
in every case.

## Fixture and replay

Use the [Phase 0 harness](../tests/performance/baseline.py) and its documented
[isolated checkout setup](performance-baseline.md) at revision
`01088c977ec269bf582890a43027c340e97f4432`. The runner reused its fixture
generator, monotonic timer, two warmups, cache reset and strace counters.
Only disposable mise cache, state and Hypothesis storage are cleared for
application-cold samples, not the filesystem page cache or installed venv.

- Keep a separate copy of the fixture's 32-record `bench.db` as `REPO_DB`.
  On `bench-032`, add a dependency on `bench-000>=1.0` and a second output
  `own-split` with a dependency on `own-split=1.0-1`. This yields the
  local/published case with no host inspection.
- Run `mise run --skip-tools pkg:plan bench-154` for the 12-recipe chain.
  For the signed variant, sign the same sync archive with a disposable Ed25519
  key, set `SigLevel = PackageNever DatabaseRequired`, allow the fixture
  `pacman-conf` wrapper to answer `GPGDir`, and let pacman's explicit private
  verification config through. Never point verification at the live keyring.
- For the full-catalog case, use the checkout's 155 recipes, the same small
  published database, and copies of Arch's `core.db` and `extra.db` and the
  local pacman database (1,767 installed records on the measurement host).
  Configure only those two sync repositories in the private config with
  `SigLevel = Never`. Run `mise run --skip-tools pkg:plan repomix`.
- Alternate baseline and restricted samples within each cache condition.
  For the restricted run, filter the iterable passed to `native_availability`
  in the disposable checkout. Keep only the 11 `bench-143>=1.0` through
  `bench-153>=1.0` requirements for the chain or `jq`, `nodejs>=20` and
  `npm` for `repomix`. The local/published case never reaches this code.
  Check that every run succeeds and produces exactly the baseline plan.
  Time the named boundary calls separately from the end-to-end samples and
  count child processes with a separate `strace -f -e trace=%process` replay.

The comparison ran on x86-64 CachyOS with an Intel Core i7-8700K and tmpfs
fixtures using mise 2026.12.5, CPython 3.14.10, pyalpm 0.12.0, libalpm 16.0.1,
and strace 7.3. There were no package builds or repository updates.

## Verification

- `mise run test` passed 72 shared Bats tests, 8 contract unit tests,
  validation of all 155 recipes, and 16 package regressions.
- `mise run py:test` passed all 533 tests in 177.41 s. The first run hit the
  shared `/tmp` quota, so the successful run used isolated tmpfs storage.
- `mise run py:lint` and `mise run lint:shell` both passed.
