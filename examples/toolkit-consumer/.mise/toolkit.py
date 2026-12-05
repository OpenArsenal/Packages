# SPDX-License-Identifier: GPL-3.0-or-later
"""Consumer-side toolkit bootstrap. Requires only mise, Git and distro Python."""

import contextlib
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
CONFIG = ".mise/config.toml"

# Reuse the pinned toolkit's read-only worker check without reading host pacman config.
CHECK_READY = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / ".mise/lib"))
from packaging_env import EnvironmentProblem, lease, readiness
try:
    with lease(root) as fd:
        readiness(root, fd, check_groups=True)
except EnvironmentProblem as error:
    raise SystemExit(str(error)) from None
"""


def git(path, *args):
    return subprocess.check_output(["git", "-C", path, *args], text=True).strip()


def verify(path, url, sha):
    if (
        path.is_symlink()
        or not (path / ".git").is_dir()
        or (path / ".git").is_symlink()
        or Path(git(path, "rev-parse", "--show-toplevel")) != path
        or git(path, "rev-parse", "HEAD") != sha
        or git(path, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD"
        or git(path, "config", "--local", "--get", "remote.origin.url") != url
        or git(path, "status", "--porcelain", "--untracked-files=all")
    ):
        raise ValueError(
            f"Unexpected or dirty toolkit checkout: {path}. Left untouched."
        )
    if (
        not all((path / name).is_file() for name in (CONFIG, "uv.lock"))
        or not (path / ".mise/tasks").is_dir()
    ):
        raise ValueError(f"Revision is not a complete toolkit: {path}")


def materialize(cache, url, revision):
    exact = bool(SHA.fullmatch(revision))
    if not exact:
        ref = f"refs/tags/{revision.removeprefix('refs/tags/')}"
        git(cache, "check-ref-format", ref)
    else:
        ref = revision
        if os.path.lexists(cache / revision):
            verify(cache / revision, url, revision)
            print(f"Reusing toolkit {revision}", flush=True)
            return revision

    with tempfile.TemporaryDirectory(prefix=".fetch-", dir=cache) as stage:
        checkout = Path(stage) / "checkout"
        checkout.mkdir()
        git(checkout, "init", "-q")
        git(checkout, "remote", "add", "--", "origin", url)
        git(checkout, "fetch", "--depth=1", "--no-tags", "origin", ref)
        sha = git(checkout, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
        if exact and sha != revision:
            raise ValueError(f"Fetched {sha}, expected {revision}")
        git(checkout, "switch", "-q", "--detach", sha)
        verify(checkout, url, sha)
        final = cache / sha
        if os.path.lexists(final):
            verify(final, url, sha)
        else:
            checkout.rename(final)
        print(f"Verified toolkit {sha}", flush=True)
        return sha


def prepare_environment(checkout):
    mise = ["mise", "-C", checkout]
    task = checkout / ".mise/tasks/py/sync"
    info = json.loads(
        subprocess.check_output([*mise, "tasks", "info", "--json", "py:sync"])
    )
    if info.get("file") != str(task) or not task.is_file() or task.resolve() != task:
        raise ValueError(f"py:sync must resolve to the candidate's own task: {task}")
    subprocess.run([*mise, "run", "--skip-tools", "py:sync"], check=True)
    # A successful task exit alone doesn't prove there is a usable environment.
    subprocess.run([sys.executable, "-IB", "-c", CHECK_READY, checkout], check=True)


def write_pin(config, cache, original, old, new):
    # Change only the canonical pin line in the template, not the rest of the TOML.
    edited, count = re.subn(
        rb'(?m)^toolkit_sha = "' + old.encode() + rb'"$',
        b'toolkit_sha = "' + new.encode() + b'"',
        original,
    )
    if count != 1 or tomllib.loads(edited.decode())["vars"]["toolkit_sha"] != new:
        raise ValueError("Expected exactly one canonical toolkit_sha line")
    mode = stat.S_IMODE(config.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=cache, prefix=".pin-", delete=False) as out:
        pending = Path(out.name)
        try:
            out.write(edited)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            if config.read_bytes() != original:
                raise ValueError("mise.toml changed during update. No pin written.")
            pending.replace(config)
        finally:
            pending.unlink(missing_ok=True)


def main():
    root = Path(os.environ["MISE_CONFIG_ROOT"]).resolve()
    config = root / "mise.toml"
    if config.is_symlink():
        raise ValueError("Expected a regular consumer mise.toml")
    cache = root / ".toolkit"
    cache.mkdir(exist_ok=True)
    with contextlib.ExitStack() as stack:
        lock = os.open(cache, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, lock)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another toolkit sync or update is running") from None
        original = config.read_bytes()
        values = tomllib.loads(original.decode())["vars"]
        url, old = values["toolkit_url"], values["toolkit_sha"]
        if not SHA.fullmatch(old) or not url.startswith("https://"):
            raise ValueError("Expected a full lowercase SHA and an HTTPS toolkit URL")
        update = os.environ["MISE_TASK_NAME"] == "toolkit:update"
        sha = materialize(cache, url, old)
        if not update:
            subprocess.run(["mise", "trust", cache / sha / CONFIG], check=True)
            return

        candidate = materialize(cache, url, os.environ["usage_revision"])
        checkout = cache / candidate
        # uv's scripts contain absolute paths, so provision only at the final path.
        subprocess.run(["mise", "trust", checkout / CONFIG], check=True)
        prepare_environment(checkout)
        verify(checkout, url, candidate)
        if old != candidate:
            write_pin(config, cache, original, old, candidate)
        print(f"Toolkit pin: {old} -> {candidate}. Review with git diff -- mise.toml.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            error.returncode if error.returncode > 0 else 128 - error.returncode
        ) from None
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
