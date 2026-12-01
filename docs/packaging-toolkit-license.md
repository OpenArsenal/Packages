# License scope for the native Python toolkit

The new pyalpm-linked readiness probe at `.mise/scripts/python-ready.py`
and its linked native tests under `tests/packaging-python/` are released
under `GPL-3.0-or-later`. Both files carry the SPDX license identifier and
the Phase 2 contributors’ copyright notice. They are the only files that
import pyalpm. The shell tasks invoke the probe as a separate command and
use its text output and exit status. They do not load the binding.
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
