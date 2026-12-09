# Packaging performance baseline · Phase 0

This baseline measures the existing toolkit at
`18c8155f94515e60385e1cb27598283639507704`. It does not change the
toolkit or benchmark builds, package publication, or live upstream services.

## What runs

Mise discovers file tasks under `.mise/tasks` and reads the project config,
including a `git log` lookup for `SOURCE_DATE_EPOCH`. A number of file tasks
run directly under system Python. Tasks that need the native environment use
`packaging_env.py` to lease the checkout, hash environment inputs, check the
readiness stamp, and run a child binding probe before handing off to a worker.
The runtime is distro CPython 3.14 with pinned `pyalpm` and `toolz` from
`uv.lock`. Pacman/libalpm, bsdtar/libarchive, and pkgctl/nvchecker still do
native work at the process boundary.

The development group adds pytest, Hypothesis, and Ruff. CI also runs shared
Bats contracts, Python recipe-contract checks, and package regressions in
separate jobs from the native pytest suite.

| Case | Command | Fixture and work |
| --- | --- | --- |
| Mise startup | `mise tasks --no-global` | Discover and render the project's task list, with the actual project config and Git checkout. |
| Dependency planning | `mise run --skip-tools pkg:plan bench-154` | Scan 155 recipes with checked-in-style `.SRCINFO`, read 32 published records, snapshot an unsigned private pacman DB, and order an unpublished 12-recipe chain. |
| Installed selection | `mise run --skip-tools pkg:select-installed --dry-run` | Scan the same catalog and match the provenance of 32 installed and published outputs using real pacman against disposable local and sync databases. |
| Archive inspection | `mise run --skip-tools repo:update --dry-run` | Inspect 64 real gzip package archives, select the newer of two versions per package, and parse the 32-entry repository database. |
| Upstream checks | `mise run --skip-tools pkg:update --json --verbose` | Check eight release recipes with the real pkgctl/nvchecker stack and fixed `manual` source results. No network fetch is performed. |
| Test execution | `python -IB -m pytest -c pyproject.toml -p no:cacheprovider --durations=15 tests/packaging-python` | Run the native suite with the same pytest settings as `py:test`, plus duration reporting. This does not include mise or environment validation. |

## Reproduce

On an Arch-compatible x86-64 system with the toolkit's usual native tools and a
ready dev environment, run the following from the repository root. The output
path must not already exist.

```sh
mise run py:sync --dev
python3 -IB tests/performance/baseline.py /tmp/packages-perf --runs 5
```

The runner benchmarks **committed HEAD**, not uncommitted edits. It creates a
temporary checkout and copies the ready `.venv` into it. It does not load the
original `.env` or `.packages`. The isolated configuration uses a private
home, mise directories, package selection, database, and archive directory.
The pacman wrappers limit the fixture commands to read-only queries and point
them at the private config. Mise runs offline with `--skip-tools` so timing
does not include resolving or installing pinned test tools. Synthetic
fixture generation is outside the packaging timings. Pytest's own fixture
setup and teardown are included in its timings. The runner checks the expected
output of the packaging cases and verifies the exit status of all timed runs.

- **Warm application cache** uses two untimed warmups before the packaging samples.
  **Cold application cache** removes the disposable mise cache and state
  directories and Hypothesis storage before each sample. The installed
  environment, checkout, binaries, and recipe and archive inputs stay in
  place. This is not a cold Linux page-cache or disk benchmark. The fixture
  ran on tmpfs and no host-wide cache was dropped. Every sample starts a new
  process tree in both regimes. Pytest's cache provider is disabled by the
  production task.
- **Timing** uses the standard library's monotonic `perf_counter` from
  process launch to exit. Child work on the critical path is included. The
  cache regimes are run in separate blocks. Samples are not traced or
  profiled. Pass `--hyperfine` to compare packaging timings with hyperfine.
- **Syscalls** come from a separate warm replay with `strace -f`. Child
  processes count successful forks or clones excluding threads. Successful
  execs count image loads, including the initial command and exec-based
  handoffs in the same process. Filesystem counts include both successful and
  failed path syscalls and directory enumeration, but exclude general
  descriptor reads and writes. They are not physical I/O counts. The runner
  omits this replay if strace is unavailable or ptrace is blocked.
- **Python hotspots** come from cProfile on direct worker invocations and a
  separate binding-probe profile, without mise or the task wrappers. Process
  waits show elapsed time attributed to a Python caller. They do not measure
  Python CPU usage or reveal child internals. The all-release JSON updater
  replaces itself with pkgctl, so that case uses the subprocess trace instead.
- **Test durations** come from one cold pass and one warm pass immediately
  afterward, with plugin autoload disabled. The suite deliberately waits
  about 31 seconds in its real timeout contract. Collecting durations in
  these two timed passes keeps the run short. No syscall replay was made for
  pytest, since its signal and timeout behavior is itself under test.

`baseline.json` contains timing samples and the syscall and exec histograms.
The output directory also keeps hyperfine exports, raw syscall traces, profiles,
and `pytest-durations-{cold,warm}.txt` outside the checkout. To read a profile, run
`python3 -m pstats /tmp/packages-perf/plan.prof` and enter
`sort cumulative` then `stats 25`.

## Environment and results

Measured December 8, 2026, on x86-64 CachyOS Linux
(`7.1.8-1-cachyos-rt-bore-lto`), Intel Core i7-8700K, 12 logical CPUs, no CPU
pinning. The source checkout was on Btrfs and disposable fixtures were on
tmpfs. Tool versions were mise 2026.12.5, CPython 3.14.10, pyalpm 0.12.0,
libalpm 16.0.1, libarchive 3.8.11, toolz 1.2.0, pkgctl/devtools 1.5.3,
nvchecker 2.22, Bash 5.3.20, Git 2.56.1, pytest 9.2.0 and Hypothesis 6.170.27.
The syscall replay used strace 7.3 in an environment that permits ptrace.

Hyperfine 2.0.0 was tried first, but on this host it reported a mean of
66 ms for two `/usr/bin/true` samples after one warmup. A direct timer
reported a 0.34 ms median after one warmup. For a subprocess-heavy cross-check,
hyperfine's warm median on installed selection was 4.489 s. The table uses
direct timings throughout rather than mixing timers or subtracting a
constant from hyperfine measurements.

Packaging timings are medians with min–max ranges in parentheses, from
five samples in each cache state. Pytest reports one observation per state.
The last three columns describe one separate warm trace per packaging case.
The full samples and syscall histograms are in [the raw results](performance-baseline.json).

| Case | Warm, s | App-cold, s | Child processes | Successful execs | Path and directory syscalls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mise startup | 0.019 (0.018–0.020) | 0.019 (0.018–0.020) | 2 | 3 | 2,226 |
| Dependency planning | 0.359 (0.350–0.374) | 0.356 (0.350–0.356) | 13 | 23 | 8,585 |
| Installed selection | 0.617 (0.615–0.633) | 0.623 (0.616–0.661) | 70 | 139 | 15,615 |
| Archive inspection | 0.786 (0.780–0.794) | 0.782 (0.774–0.788) | 70 | 137 | 15,065 |
| Upstream checks (offline) | 1.895 (1.884–1.924) | 1.901 (1.874–1.921) | 179 | 117 | 26,744 |
| Native pytest (one pass) | 178.36 | 177.41 | — | — | — |

The warm and app-cold timing ranges overlap for all five packaging cases.
Clearing application state did not separate the timings on this host.

## What the measurements point to

- **Upstream check orchestration fans out the most.** Eight fixed results
  produced 179 child processes and 26,744 path or directory syscalls. The
  trace included eight nvchecker, 49 grep, and 41 jq execs. This cost is
  present even without network latency.
- **Selection and archive inspection spend most of their profiled time at
  the pacman boundary.** Selection ran 67 native queries, including 64
  per-package packager queries, and spent 0.566 s of its 0.596 s profiled
  runtime in `query()`. Archive inspection ran `pacman -Qp` 64 times and
  spent 0.526 s of its 0.592 s in `identity()`. The shell shims and their
  exec handoffs count in the trace but are fixture overhead, not extra
  production pacman launches.
- **Planning time is outside the resolver on this graph.** In the 0.205 s
  worker profile, imports accounted for about 0.076 s, native availability
  for 0.065 s, and 156 recipe reads for 0.049 s. The two calls to the pure
  planner together were under 1 ms. Separately, the profiled binding probe
  took 0.090 s, with 0.078 s attributed to imports. Profile values are
  cumulative and should not be added to end-to-end timings.
- **The test suite's slowest single case is a deliberate wait.** The cold
  run attributed 31.27 s to `test_checker_real_timeout_escalation`. Several
  expired-key trust cases each took about 4.5–4.7 s. Test time is therefore
  not a proxy for packaging command latency.

A follow-up should first test ways to reduce native work or process fan-out
while preserving the existing provenance and signature behavior. The baseline
does not establish a production speedup or call for an algorithm rewrite.

## Scope limits

The synthetic dataset is sized to the checkout's 155 recipes but is not a
survey of their contents. It omits missing-`.SRCINFO` calls to makepkg,
large real package payloads, host trust and keyring copying during planning,
and network-dependent checks. The numbers cannot be extrapolated linearly
to the live corpus, other package managers, or an empty filesystem cache.

## Validation

`mise run test` passed in a separate disposable checkout. It ran 72 shared
Bats tests, 8 contract unit tests, the full 155-recipe contract pass, and 16
package regressions. ShellCheck, mise task validation, and Ruff checks on the
benchmark runner passed. Both timed pytest passes passed all 504 tests.
