# License scope for the native Python toolkit

The pyalpm-linked bootstrap and readiness probe at `.mise/lib/packaging_env.py`,
the combined Phase 3 planner (`.mise/lib/pkg/planner_cli.py` and
`.mise/lib/pkg/planner_core.py`), and their applicable Python tests and
test harness under `tests/packaging-python/` use `GPL-3.0-or-later`.
The Phase 4 checker at `.mise/lib/pkg/installed_check.py` and the
applicable Python tests and fixture harness for installed consumers
also use `GPL-3.0-or-later`. `tests/fixtures/planner-contract.json` is
covered as planner test data. The Phase 5A Python entrypoints and environment
tests also use `GPL-3.0-or-later`. The probe retains
its Phase 2 copyright notice alongside the Phase 5A notice.
The covered Python files carry the SPDX license identifier and the
applicable contributors’ copyright notices. Phase 5B extends this scope to
the four Python task entrypoints, the installed selection and cleanup modules
in `.mise/lib/pkg/`, the repository formatter in `.mise/lib/repo/`, and their
Python tests. The installed checker retains its Phase 4 attribution. The
build and preview tasks use the leased Python planner worker. The frozen Bash
test oracles retain the original Bash code's licensing.
Phase 6 extends the same scope to the recipe updater, shared catalog, staging
and codec modules under `.mise/lib/pkg/`, the native dependency probe, the AUR
importer under `.mise/lib/aur/`, their entrypoints and their Python tests.
The relocated public trust helper retains its Phase 3 notice. The two
package-local codec forwarding scripts carry the toolkit license. Package
recipes, patches and application runtime files retain their own terms.
Phase 7 extends the toolkit scope to the repository record reader, creation,
host refresh, publication, reconciliation, pruning and capture modules in
`.mise/lib/repo/`, their Python entrypoints and their Python tests. The
Phase 7 native-command fixture carries its own toolkit SPDX notice. The
[original Phase 7 source snapshot](https://github.com/OpenArsenal/Packages/tree/c5c2ae33da78744077bb6d3c5f0ca5e4dafcec0b/tests/fixtures/phase7-repo/.mise)
retains its original licensing and notices, including the Phase 5B
attribution for the Python formatter.
The Phase 8 build, request-file and chroot modules, their Python entrypoints
and tests carry the same toolkit license. The
[original Phase 8 source](https://github.com/OpenArsenal/Packages/tree/4e98ec1a2eb2929e75835432f40d1e93205afd9e)
retains its original notices.
The full license text is in [LICENSES/GPL-3.0-or-later.txt](../LICENSES/GPL-3.0-or-later.txt).

This is not a repository-wide license. It does not change the license of
any package recipe, vendor library, upstream patch, existing script, or
unrelated code. The pinned upstream pyalpm source retains its own copyright
notices and GPL-3.0-or-later terms. See the pinned upstream
[AUTHORS](https://github.com/archlinux/pyalpm/blob/538375f2d265830fda17d64f511aec0c12602376/AUTHORS)
and [LICENSE](https://github.com/archlinux/pyalpm/blob/538375f2d265830fda17d64f511aec0c12602376/LICENSE).
The source archive is referenced by the lockfile, not bundled in this
repository. Other dependencies retain their respective licenses. Do not remove their notices or present them as OpenArsenal code.

Before public distribution, confirm the rights to distribute each new
covered contribution and retain the applicable notices and license text.
Phase 2 does not publish wheels, virtual environments, or toolkit images.
If a later release distributes object code or bundles linked components,
review the combined work, the relevant licenses, and the complete
corresponding-source obligations under GPLv3 sections 5 and 6 before
release. Locally building pyalpm does not resolve those obligations for a
later distributor.
