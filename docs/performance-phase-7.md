# Packaging performance · Phase 7

Pruning now uses publication's archive inspector in strict mode, with up to
64 eligible paths per pacman launch. Repository database parsing, paccache
selection, orphan-first output order, and capture and recovery are unchanged.
Pruning still validates every returned row and rejects any native stderr or
nonzero status. It rechecks inspected archive identities and retention-selected
symlink chains before producing a plan or removing anything. A failure in a
later batch cannot apply an earlier batch.

## Reproduce

Run from the toolkit checkout with a ready development environment, pacman,
paccache, mise, and optional strace on PATH. Strace needs permission to trace
its own children. The output directory must not exist.

```sh
python3 -B tests/performance/prune.py /tmp/packages-prune-measurements \
  --before 588b6146705fc0ceb60957a6e41767dd9589572a --runs 5
```

The runner clones the baseline into two temporary checkouts and overlays only
the working-tree `prune.py` and `publication.py` in the second one. It reuses
the Phase 0 fixture's private pacman root, database, configuration, and
read-only query wrapper. Preview and malformed runs leave the fixture intact.
Each apply run starts from a fresh copy, and the runner checks exactly which
paths and signatures remain. No command uses the live repository or touches
the host page cache.

Each eight-archive group has an indexed three-entry symlink chain, a retained
regular archive, an old regular archive, a retention-selected old symlink,
an unselected dangling symlink, and a regular orphan. Signatures are
additional directory entries, including an alias for the protected signature.
There are four eligible queries and five removable entries per group
(including removable signatures). The malformed replay replaces one regular
orphan with invalid bytes and must exit without removing anything.
The fixtures exercise signature handling as directory entries, not
cryptographic signing or a host trust database.

Timing covers `mise run --skip-tools repo:prune` with `--dry-run` for preview
and `--quiet` for apply and rejection. Each median uses five untraced samples.
Warm samples follow two untimed runs. Application-cold samples discard the
private mise cache and state before each launch but keep filesystem page
caches and installed tools. Fixture recreation, result checking, tracing, and
profiling are outside the measured interval. The runner verifies preview
order across runs and both revisions.

Filesystem operations are path and directory syscalls from a separate strace
replay per cache condition, including failed lookups but excluding general
descriptor reads and writes. Counts are not physical I/O. Child-process totals
exclude threads and the initial mise process. The pacman wrapper and its exec
of the real binary count as one launch.

## Results

Measured on x86_64 CachyOS with an Intel Core i7-8700K and tmpfs, using
mise 2026.12.5, pacman 7.1.0/libalpm 16.0.1, paccache 1.13.1, and strace 7.3.
The full [raw results](performance-phase-7.json) include samples, profile
times, and source hashes for the snapshot measured.

All numbers are baseline → batched. Pacman launches and child-process totals
were identical in the warm and application-cold replays for each revision.

| Archives | Workload | Warm ms | App-cold ms | Pacman launches | Child processes | Warm filesystem calls | App-cold filesystem calls |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 64 | Preview | 563.3 → 294.0 | 555.7 → 289.6 | 32 → 1 | 53 → 22 | 11,750 → 7,364 | 11,828 → 7,442 |
| 64 | Apply | 561.9 → 302.9 | 554.8 → 294.2 | 32 → 1 | 53 → 22 | 12,246 → 7,860 | 12,324 → 7,938 |
| 64 | Malformed | 320.9 → 291.8 | 334.1 → 291.5 | 4 → 1 | 25 → 22 | 7,471 → 7,175 | 7,549 → 7,253 |
| 256 | Preview | 1,428.6 → 322.0 | 1,383.8 → 320.2 | 128 → 2 | 149 → 23 | 27,446 → 9,618 | 27,524 → 9,696 |
| 256 | Apply | 1,377.1 → 329.0 | 1,375.3 → 325.9 | 128 → 2 | 149 → 23 | 29,382 → 11,554 | 29,460 → 11,632 |
| 256 | Malformed | 327.4 → 304.0 | 325.0 → 301.8 | 4 → 1 | 25 → 22 | 8,575 → 8,431 | 8,653 → 8,509 |
| 1,024 | Preview | 4,659.1 → 421.0 | 4,629.5 → 413.3 | 512 → 8 | 533 → 29 | 90,236 → 18,924 | 90,314 → 19,002 |
| 1,024 | Apply | 4,774.1 → 537.6 | 4,759.2 → 543.9 | 512 → 8 | 533 → 29 | 98,572 → 27,260 | 98,650 → 27,338 |
| 1,024 | Malformed | 359.3 → 335.4 | 357.3 → 329.1 | 4 → 1 | 25 → 22 | 12,995 → 12,851 | 13,073 → 12,929 |

Warm apply took 46.1%, 76.1%, and 88.7% less time as size increased. The malformed
fixture hits the bad file near the start of inspection. The batched query
can visit more paths in its failing batch than the baseline visits before
aborting. Neither revision applied any removals, and the small speedup on
that path should not be generalized to other failure positions.

## Removal-phase scans

A separate cProfile replay runs the Python worker directly. It measures the
cumulative wall time of `current_entries` (including its directory reads) and
of the enclosing `remove_archives` phase. Times are from one replay per
revision and size, not the application medians above.

| Archives | Removable entries | Directory scans (both) | Scan time, ms | Whole removal, ms |
| ---: | ---: | ---: | ---: | ---: |
| 64 | 40 | 42 | 0.51 → 0.52 | 1.91 → 1.87 |
| 256 | 160 | 162 | 5.87 → 5.92 | 12.09 → 12.18 |
| 1,024 | 640 | 642 | 90.43 → 92.87 | 137.31 → 142.20 |

Each removal still enumerates the pinned directory to detect a competing
creation that could share its last timestamp. The two extra scans check
recovery. At 1,024 archives, directory scans took about 65% of the profiled
removal phase after batching. Removal still scales with both the number of
entries removed and the directory entries scanned each time. These checks
were not changed. Large production archives, cryptographic verification, and
cold physical storage are outside the measurement.

## Verification

`mise run test` passed 72 shared Bats cases, 16 package regressions,
eight contract unit tests, and 155 recipe contracts. `mise run py:test`
passed all 549 native tests, including strict batch rejection and mutation
tests. `mise run py:lint`, `mise run lint:shell`, and
`mise run py:fmt --check` passed. Mise validated the tasks from both the
root and the packages directory.
