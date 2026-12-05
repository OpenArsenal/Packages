# Phase 7 prune recovery on Btrfs

All five prune race regressions at merged commit `4e98ec1a` failed on disposable Btrfs and passed on tmpfs. Each pytest invocation ran one unchanged race test. A wrapper observed the initial tree, the exception and stderr from the real capture operation, and the final tree. The machine-readable results include file contents, symlink destinations, actual recovery names and individual pytest exit statuses. Paths are relative to the case directory. [Ten recorded outcomes](phase7-prune-race-observations.json)

| Injected race | Btrfs result | tmpfs result |
| --- | --- | --- |
| Replace old archive before capture | Original orphan and competing replacement remained in recovery. No path was reported. | Original orphan restored. Competing replacement retained and reported. |
| Move old archive away | Orphan remained in recovery without a diagnostic. Moved archive survived. | Orphan restored. Moved archive survived. |
| Replace old archive and create colliding orphan | Both captured files remained in recovery without diagnostics. | Both recovery paths reported. Newly created orphan survived. |
| Retarget repository symlink | All captured entries remained in recovery without diagnostics. | All three recovery paths reported. Outside file survived. |
| Recreate signature after first deletion | Old archive and signature remained in recovery without diagnostics. | Old archive restored. Competing signature survived and original signature recovery path was reported. |

**Cause.** The capture directory descriptor is opened while the directory is empty. On this Btrfs mount, after a rename into that directory, the first `os.listdir(held)` returned an empty list. The next enumeration returned the new entry. A newly opened descriptor for the same directory saw the entry on its first enumeration. On tmpfs both descriptors saw it immediately. The first empty listing skips the entire restoration and diagnostic loop in the exception handler. The injected exceptions themselves occurred as expected on both filesystems.

**Proposed fix.** At each membership check and recovery enumeration in `remove_archives`, open `"."` relative to the pinned directory descriptor, list that new descriptor and close it in a finally block. Continue doing stat, link, unlink and rename relative to the original pinned descriptors. This retains the inspected directory identity after alias replacement and gives each enumeration a fresh open file description. The change tested in a disposable copy replaces the three `os.listdir` calls in `prune_capture.py`. All five existing cases passed on each filesystem with that change. Audit the two directory reads in `prune.py` separately before landing a Phase 7 repair. Keep the race tests and qualify restoration on the deployment filesystem before approving that repair.
