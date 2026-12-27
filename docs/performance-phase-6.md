# Test execution and CI latency · Phase 6

> Test commands, fixtures and CI results below refer to historical revisions.

Keep two independent native pytest processes in CI. The two slow contract
modules run together and the other process discovers the rest of the suite.
That overlaps the real 30-second timeout and one-second kill grace period
with useful work. Plain `mise run py:test` still runs the full suite serially.
The shards collect 132 and 401 cases, with no overlap or missing node IDs.

## Local measurements

The baseline was `f65e35c8` on CachyOS x86-64 (Core i7-8700K, mise
2026.12.5, Bats 1.14.0, CPython 3.14.10 and pytest 9.2.0). Timed runs used
disposable Git checkouts, the same pinned tools, the same virtual environment
contents, unchanged test fixtures, and a private network-disabled namespace.
The repeated series used one physical core and its sibling thread per lane.
Machine-wide load varied, and two abandoned pilots overlapped some lanes
before their process groups were stopped. The warm and application-cold
series are not a controlled comparison of the effect of caching. These are
wall times, not CPU times.

Warm and application-cold each use five successful samples. Warm reuses
task-specific mise state/cache and Hypothesis storage across invocations.
Application-cold starts those directories empty. Test temp trees are fresh
for every sample, pytest's cache provider stays disabled, and the kernel page
cache is not flushed. Both conditions already have the tools, the development
environment and the pinned Bats helpers installed. A separate five-pair
experiment measured fresh Bats helper downloads against the installer with
the helpers already present.

| Baseline task | Warm | Application-cold |
| --- | ---: | ---: |
| `test:install-libs` (helpers present) | 0.069 s | 0.073 s |
| `test:unit` | 0.409 s | 0.440 s |
| `test:integration` | 64.49 s | 64.41 s |
| `test:contracts` | 3.03 s | 2.66 s |
| `test:regressions` | 4.79 s | 4.87 s |
| `test` (old sequential entrypoint) | 70.88 s | 71.13 s |
| `lint:shell` | 0.150 s | 0.182 s |
| `doctor --python` | 0.318 s | 0.397 s |
| `py:lint` | 0.319 s | 0.381 s |
| `py:fmt --check` | 0.316 s | 0.379 s |
| `py:test` | 223.75 s | 221.68 s |

| Local scheduling comparison | Warm | Application-cold |
| --- | ---: | ---: |
| Contracts then regressions, two mise invocations | 7.14 s | 7.22 s |
| Contracts and regressions, two mise jobs | 5.07 s | 5.24 s |
| Bats package regressions, one worker | 4.17 s | 4.17 s |
| Bats package regressions, two workers | 3.11 s | 2.98 s |
| Bats package regressions, four workers | 3.36 s | 3.41 s |
| Native pytest, two shards on one physical core | 214.54 s | 133.56 s |

Package contract/regression scheduling reduced the local step time by
**29.0% warm and 27.4% application-cold**. The Bats regression experiments
favored two workers over four, but would require a parallel runner for a
relatively short step. A single full 88-case pilot using one, two and four
Bats workers took 49.09, 28.58 and 35.87 s respectively.

The one-core native medians were 4.1% faster warm and 39.8% faster
application-cold, with individual warm runs slower than serial under
contention. In a separate matched check on the **same two physical cores**
with fresh task state for each arm, serial took 178.68 s and two shards
took 86.20 s, a **51.8% reduction** in that pair. Both shards passed. This
supports using two workers on the
[four-vCPU public GitHub runner](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job).
It does not predict a 51.8% hosted speedup.

The package CI step can overlap contracts and regressions in one mise run.
The local test graph also schedules unit, integration, contract, and
regression tasks directly and provisions Bats helper libraries only for the
suite that loads them. No Bats worker dependency was added. File-level Bats
parallelism was measured with the host's GNU Parallel, but the CI workflow
does not rely on its availability. Four workers are not justified.

## Where native time went

The separate `--durations=30` profile took 176.52 seconds end to end. Pytest
reported 0.66 s of fixture setup, 173.61 s in test calls and 0.15 s of
teardown, with the remainder outside those reported phases. The call phase
includes any fixture work performed inside a test. Synchronous
`subprocess.run` times are a subset of this profile, not additional time.
They do not count child subprocesses recursively or direct `Popen` waits.

| Cost | Observed wall time |
| --- | ---: |
| Real timeout and kill escalation (one test, direct `Popen`) | 31.36 s |
| Build/chroot contract module | 39.91 s |
| Installed contract module, including the timeout test | 51.21 s |
| Repository trust module | 27.05 s |
| Synchronous mise calls, 91 | 47.58 s |
| Synchronous pacman-conf calls, 1,725 | 11.02 s |
| Synchronous GnuPG and gpgconf calls, 1,226 | 6.61 s |

The contract tests run both the reference and current implementation where
required. A single task-metadata listing could not replace per-task
`mise tasks info`: it omits the parsed usage specification these tests
assert. Native pacman, signature verification, process cleanup and the
timeout itself are coverage. They remain in place.

Whole-module shards keep existing fixture reuse. They don't duplicate the
session-scoped reference checkout unpack or the module-scoped signer set.
For example, the trust matrix could replace 72 public-key exports with
four immutable exports and could reuse signed archive bytes, but even
**all** measured direct GnuPG work was 3.67 s.
Sharing live keyrings or package databases would compromise isolation.
There was no reason to rewrite collection transforms or add a cache for
them. ABI readiness, including the lease and the loaded-lib validation, was
about 0.36 s per independent probe. It stays on every test and lint task
entrypoint, including both CI shards.

## Actual GitHub Actions baseline

These are the five latest completed runs retrieved on December 9, 2026.
The [run for the baseline commit](https://github.com/OpenArsenal/Packages/actions/runs/48336341897)
and the other four runs are recorded in the [raw samples](performance-phase-6.json).
The Actions API reports timestamps to the nearest second. Some older runs
used a different name for the package test step.

| GitHub job or step | Median | Range |
| --- | ---: | ---: |
| Native Python on Arch job | 168 s | 165–235 s |
| Prepare the namespace launcher | 15 s | 10–20 s |
| Provision the pinned Arch userspace | 37 s | 33–44 s |
| Run the unprivileged offline native suite | 116 s | 109–176 s |
| Shared workflow tests job | 53 s | 49–66 s |
| Install Bats libraries and run shared tests | 44 s | 36–56 s |
| Package contracts and regressions job | 14 s | 12–20 s |
| Package contract and regression test step | 5 s | 4–6 s |

The workflow requests only Bats and ShellCheck in the shared job and only
Bats in the package job. The Arch job still installs its own pinned uv,
uses the pinned image digest, builds from the locked dependency inputs, and
checks the lockfile before and after offline testing. The user namespace,
zero effective capabilities, read-only userspace, and package signatures
are unchanged. In particular, `pacman-contrib` stays because a native test
runs the real `paccache`.

Caching exact digest-addressed image layers or verified source downloads
could be safe. No new cache was added. The Actions mise cache already
handles the requested test tools. The Bats helper installer took 1.737 s
without the helpers and 0.014 s with them in place. That didn't
justify cross-run executable caching, and snapshotting a rolling Arch
rootfs, built pyalpm wheels, or a provisioned virtual environment would
need a stronger key than the lockfile and base image digest alone.
The namespaces and package signature checks are not traded for faster
provisioning. There are no post-change hosted timings because the change
was not pushed.

## Reproduction and verification

Run each listed task independently with `mise run <task>`. For the package
comparison, measure `mise run test:contracts && mise run test:regressions`
against `mise run -j 2 test:contracts ::: test:regressions`. For the native
comparison, measure `mise run py:test` against:

```sh
mise run -j 2 py:test --shard contracts ::: py:test --shard remaining
```

Use the same environment and pytest flags as the
[original benchmark](performance-baseline.md) for the duration replay.
With `--collect-only -q`, compare the full test node ID set to the union of
the two nonoverlapping module selections. For the Bats worker comparison,
use `bats --jobs N tests/packages` with `N` equal to 1, 2 or 4, adding
`--no-parallelize-within-files` for the two parallel counts. Use a fresh
temporary directory for each timed execution. The raw JSON uses the
existing benchmark's `median_ms` and `samples_ms` format.

- `mise run test` passed 72 shared Bats tests, eight contract unit tests,
  validation of all 155 recipes, and 16 package regressions.
- `mise run py:test` passed all 533 native tests.
- `mise run py:lint`, `mise run lint:shell`, `mise run py:fmt --check` and
  workflow lint passed.
