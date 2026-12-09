# Installed-package selection performance · Phase 2

Against Phase 1 (`966a6966`), batching installed and repository metadata reduced
the warm median by 82.9% and the application-cold median by 82.4%.

| Metric | Phase 1 | Phase 2 |
| --- | ---: | ---: |
| Warm median | 628.594 ms | 107.353 ms |
| Application-cold median | 621.476 ms | 109.484 ms |
| Native `pacman -Qi` launches | 32 | 1 |
| Native `pacman -Si` launches | 32 | 1 |
| Total child processes | 70 | 8 |

Both runs used the installed-selection case of the [Phase 0 harness](performance-baseline.md)
with 155 recipes, 32 installed and published outputs, real pacman 7.1.0, and
temporary databases on tmpfs. The harness checked that both versions returned
the same 32 outputs in order and did not write a selection. It took five samples
per cache state using `perf_counter`, with two warmups before the warm samples
and disposable application state cleared before each cold sample. The only code
overlaid on the Phase 1 benchmark checkout was `installed_selection.py`. Counts
came from separate warm strace 7.3 replays and count native pacman launches once,
without double-counting the fixture wrapper's exec.

| Samples (ms), in run order | Phase 1 | Phase 2 |
| --- | --- | --- |
| Warm | 628.594, 628.797, 635.446, 628.075, 621.401 | 107.353, 108.667, 107.479, 104.811, 105.715 |
| Application-cold | 634.446, 642.965, 620.547, 618.357, 621.476 | 104.768, 107.972, 109.484, 111.080, 109.664 |

The direct worker profile fell from 603 ms to 70 ms. The five remaining native
queries still dominated at 41 ms cumulative, with 38 ms in subprocess polling.
Python imports took about 15 ms and the recipe scan took 10 ms. The two metadata
batch calls took 19 ms including the queries, with about 1 ms of direct Python
work in the batch parser. The worker profile excludes mise startup and its task
wrapper. This is not a benchmark of a cold Linux page cache or recipes that need
`makepkg --printsrcinfo`.

The task keeps pacman's native configuration and diagnostics, including the
explicit sync repository target. The existing real-database descriptor tests show
that pyalpm can still return a package for a damaged local descriptor, so it does
not replace the descriptor integrity check. Selection still runs under isolated
system Python without requiring the project virtual environment.
