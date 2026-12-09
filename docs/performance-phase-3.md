# Installed upstream checks · Phase 3

Phase 3 changes the read-only `check-installed` task. The original Phase 0
upstream benchmark measures `pkg:update --json --verbose`, which uses pkgctl
and never calls the installed checker. Its 1.895 s historical warm median is
not the before value for this change. A fresh replay from HEAD
(`966a696607b538c1ea2996fda34f8d10e87df9ba`) measured 1.911 s warm and 1.936 s
application-cold. The updater was left unchanged.

## Process attribution

The original and fresh updater strace replays both contained 179 child
processes. Counts below exclude threads and the initial mise process. An exec
handoff does not add a process.

| Origin | Child processes |
| --- | ---: |
| Mise startup (template shell and its `git log`) | 2 |
| Mise task launch (system Python, then execs into the venv worker, then pkgctl) | 1 |
| Python environment readiness (isolated binding probe) | 1 |
| pkgctl startup and teardown (2 Bash subshells, 1 grep, mktemp, rm, tput, final jq) | 7 |
| pkgctl per-recipe orchestration (8 Bash subshells, 6 grep, 5 jq, 1 vercmp per recipe) | 160 |
| nvchecker (1 per recipe, peak 1) | 8 |
| Timeout wrappers and nvchecker child processes (manual sources) | 0 |
| **Total** | **179** |

The checks behind the grep, jq and vercmp calls are necessary. Their child
processes and the command-substitution subshells are avoidable orchestration
when validation, parsing and comparison happen in-process. Removing them
from the updater would require replacing pkgctl and revalidating its separate
contract. HEAD's installed checker already does those steps in Python. Its trace contains 21 child processes in both
versions: two for mise startup, one for the task and its Python exec handoff,
one binding probe, one pacman query, eight GNU timeout supervisors and eight
nvchecker launches. The manual sources spawn no children. The timeout
supervisors enforce the existing recipe deadline, process-group escalation
and exit codes.

## Batching and worker limit

nvchecker 2.22 already runs multiple named entries inside a single config
using its own bounded concurrency. One invocation still has one working
directory and one set of process-wide options (including keyfile, proxy,
source defaults and HTTP timeout). Renaming colliding tables could also change
source defaults derived from an entry name. A native probe with a successful
manual entry and a failing entry returned both the manual version and an
aggregate exit status of 3. A merged invocation would also have one outer
timeout, so there's no general way to preserve independent recipe deadlines
and log/failure decisions. See the [nvchecker configuration documentation](https://nvchecker.readthedocs.io/en/latest/usage.html).

Keep one invocation per recipe, including recipes with multiple entries.
Only checks with a single allowlisted built-in source, no global options after
state-file removal and no explicitly mutating HTTP options can overlap.
Other checks run serially between groups of eligible work. The pool adds no
retries, does not change nvchecker's options and limits the additional burst
of eligible checks. Two workers were the lowest tested count with a clear
improvement under both fixture conditions.

Each worker gets an independent stateless copy next to the same private
invocation keyfile, and runs in its recipe directory. Output stays in recipe
order, with existing strict-mode statuses, error classifications and credential
redaction. Each started check still gets 30 seconds plus the existing one-second
kill grace. On interruption, the checker stops launches, kills active process
groups, waits for their supervisors and removes the temporary files. Processes
that deliberately detach from those groups are outside that guarantee.

## Measurements

The runs reused the Phase 0 harness fixture and timer. The
`pkg:update` replay used the original eight fixed-version `manual` sources.
To exercise `check-installed`, the same eight recipes were also added at
`1.0-1` to the fixture's private local pacman database. The expected report
contained eight current and 32 skipped packages. The same checkout inputs
and fixture were used for every installed-check variant. Each variant had
five samples per condition, with two warmups for warm runs and temporary
mise cache and state removed before each application-cold sample. Counts and
peak live nvchecker processes come from separate strace 7.3 replays excluding
threads. This isn't a cold page-cache benchmark.

| Variant | Warm median | App-cold median | Children | nvchecker launches | Peak workers |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD (serial) | 1.801 s | 1.769 s | 21 | 8 | 1 |
| 1 worker | 1.770 s | 1.776 s | 21 | 8 | 1 |
| 2 workers (final) | 1.098 s | 1.073 s | 21 | 8 | 2 |
| 4 workers | 0.790 s | 0.748 s | 21 | 8 | 4 |
| 8 workers | 0.649 s | 0.650 s | 21 | 8 | 8 |

The final build was 39.0% faster warm and 39.3% faster application-cold. The sweep tested the initial four-worker implementation at 1, 2, 4 and 8.
The two-worker result is a separate replay of the final build. It also
sets a process group explicitly before launching GNU timeout.

| Offline samples (ms) | HEAD | Final |
| --- | --- | --- |
| Warm | 1768.122, 1842.364, 1873.043, 1801.267, 1762.715 | 1098.376, 1108.067, 1119.497, 1091.320, 1096.072 |
| Application-cold | 1798.439, 1768.998, 1759.441, 1918.600, 1741.127 | 1082.725, 1072.701, 1062.582, 1074.490, 1073.230 |

A second run inserted a deterministic 200 ms delay immediately before each real
nvchecker invocation, using a wrapper that execs nvchecker in the same process.
It made no network requests and does not measure live service performance.

| Variant | Warm median | App-cold median | Children | nvchecker launches | Peak workers |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD (serial) | 3.535 s | 3.490 s | 21 | 8 | 1 |
| 1 worker | 3.459 s | 3.470 s | 21 | 8 | 1 |
| 2 workers (final) | 1.919 s | 1.946 s | 21 | 8 | 2 |
| 4 workers | 1.183 s | 1.167 s | 21 | 8 | 4 |
| 8 workers | 0.879 s | 0.868 s | 21 | 8 | 8 |

With the inserted delay, the two-worker improvement was 45.7% warm and
44.2% application-cold. The eight-worker run illustrates the potential
of overlapping waits, but it also quadruples the concurrency of the final cap.
No live upstream requests were made.

The direct worker profile (excluding mise and readiness) fell from 1.594 s
to 0.872 s. HEAD spent 1.510 s waiting on subprocesses. After the change,
ordered collection took 0.838 s including waits, while config validation
took 2 ms and result classification took 29 ms including its lazy imports.
The remaining cost is mostly repeated nvchecker process startup on this
offline fixture. Live checks can also be dominated by upstream latency,
and serial checks and a slow oldest recipe can limit pool utilization.

To repeat, use the fixture and timing setup in [Phase 0](performance-baseline.md).
Add the eight `bench-032` through `bench-039` local DB descriptors before
timing `mise run --skip-tools check-installed`. Test other caps by changing
`MAX_WORKERS` only in the disposable checkout. A separate
`strace -f -e trace=%process` replay captures successful child creation and
the lifetimes of nvchecker images without affecting the timing samples.
