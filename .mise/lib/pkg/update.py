# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Select, check and stage release or commit-based recipe updates."""

import ctypes
import json
import locale
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

import pyalpm

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import Recipe, Requirement, candidate_index, parse_recipe, parse_spec
from native_probe import InspectionError, inspect_target
from staging import stage_recipe


def commit_names(directory):
    with (Path(directory) / ".nvchecker.toml").open("rb") as stream:
        config = tomllib.load(stream)
    return {
        name
        for name, settings in config.items()
        if isinstance(settings, dict)
        and settings.get("source") == "git"
        and settings.get("use_commit") is True
    }


def normalize(result, commits):
    """Compare a Git describe suffix to the remote commit, not via vercmp."""
    if result["pkgbase"] not in commits or result["status"] == "failure":
        return
    local = result["local_version"] or ""
    remote = result["upstream_version"] or ""
    # Git describe uses .g<commit>; DKMS recipes may instead use
    # YYYY.MM.DD+<commit>. Preserve both package version schemes.
    match = re.search(
        r"(?:\.g|^\d{4}\.\d{2}\.\d{2}\+)([0-9a-f]{7,64})$", local, re.IGNORECASE
    )
    if not match or not re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", remote, re.IGNORECASE
    ):
        result.update(
            status="failure",
            out_of_date=False,
            message="cannot compare Git commits; rebuild manually to refresh pkgver",
        )
        return
    current = remote.lower().startswith(match[1].lower())
    result.update(
        status="success",
        out_of_date=not current,
        message=None if current else "upstream Git commit changed; rebuild required",
    )


def check(mode, verbose, directories):
    try:
        return check_results(mode, verbose, directories)
    except (OSError, TypeError, ValueError) as exc:
        print(f"error: version check: {exc}", file=sys.stderr)
        return 1


def check_results(mode, verbose, directories):
    commits = set().union(*(commit_names(path) for path in directories))
    proc = subprocess.run(
        ["pkgctl", "version", "check", "--verbose", "--json", *directories],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 2):
        print(f"error: pkgctl check exited {proc.returncode}", file=sys.stderr)
        return proc.returncode
    results = json.loads(proc.stdout)
    fields = {
        "pkgbase",
        "status",
        "message",
        "out_of_date",
        "local_version",
        "upstream_version",
    }
    if not isinstance(results, list) or len(results) != len(directories):
        raise ValueError("incomplete pkgctl JSON results")
    names = set()
    for result in results:
        if (
            not isinstance(result, dict)
            or not fields <= result.keys()
            or not isinstance(result["pkgbase"], str)
            or result["status"] not in ("success", "warning", "failure")
            or not isinstance(result["out_of_date"], bool)
            or any(
                result[key] is not None and not isinstance(result[key], str)
                for key in ("message", "local_version", "upstream_version")
            )
        ):
            raise ValueError("invalid pkgctl JSON result")
        if result["pkgbase"] in names:
            raise ValueError("duplicate pkgctl package result")
        names.add(result["pkgbase"])
        normalize(result, commits)
    if not commits <= names:
        raise ValueError("missing Git package results")

    failures = [item for item in results if item["status"] == "failure"]
    outdated = [
        item for item in results if item["status"] != "failure" and item["out_of_date"]
    ]
    current = [
        item
        for item in results
        if item["status"] != "failure" and not item["out_of_date"]
    ]

    if mode == "json":
        json.dump(results if verbose else failures + outdated, sys.stdout, indent=2)
        print()
    elif mode == "list":
        if not failures:
            for item in outdated:
                print(item["pkgbase"])
    else:
        if verbose and current:
            print("Up-to-date")
            for item in current:
                detail = item["message"] or "current version is latest"
                print(f"  ✓ {item['pkgbase']}: {item['local_version']} ({detail})")
        if outdated:
            print("Out-of-date")
            for item in outdated:
                name = item["pkgbase"]
                if name in commits:
                    print(
                        f"  ! {name}: upstream Git commit changed "
                        f"({item['local_version']} -> {item['upstream_version']})"
                    )
                    if mode == "apply":
                        print(f"    Rebuild with: mise run pkg:build {name} --force")
                else:
                    print(
                        f"  ! {name}: upgrade from version "
                        f"{item['local_version']} to {item['upstream_version']}"
                    )
        elif not failures and not (verbose and current):
            print("All checked packages are up to date.")
    for item in failures:
        print(f"error: {item['pkgbase']}: {item['message']}", file=sys.stderr)
    return 1 if failures else 0


def selected(root: str, selection: str, explicit: str) -> list[Path]:
    if explicit:
        try:
            names = shlex.split(explicit)
        except ValueError:
            raise ValueError("unable to decode task arguments") from None
        if not names:
            raise ValueError("no package names supplied")
    else:
        file = Path(selection)
        if os.path.isfile(selection):
            try:
                lines = file.read_bytes().split(b"\n")
            except OSError:
                raise ValueError(
                    f"unable to read package selection: {selection}"
                ) from None
            names = [
                os.fsdecode(name)
                for line in lines
                if (name := line.split(b"#", 1)[0].strip())
            ]
        elif (
            not os.path.lexists(selection)
            and file.parent.is_dir()
            and os.access(file.parent, os.X_OK)
            and not selection.endswith("/")
        ):
            names = []
        else:
            raise ValueError(f"invalid package selection file: {selection}")
    dirs = []
    if names:
        physical = Path(root).resolve(strict=True)
        for name in names:
            if name in {"", ".", ".."} or "/" in name:
                raise ValueError(f"expected a package name, not a path: {name}")
            path = Path(root) / name
            if path.is_dir() or path.is_symlink():
                real = path.resolve(strict=True)
                if real == physical or not real.is_relative_to(physical):
                    raise ValueError(f"package directory escapes PACKAGES_DIR: {path}")
            if not (path / "PKGBUILD").is_file():
                if explicit:
                    raise ValueError(f"package not found: {name}")
                print(
                    f"Skipping selected package not found in repository: {name}",
                    file=sys.stderr,
                )
            elif not (path / ".nvchecker.toml").is_file():
                if explicit:
                    raise ValueError(f"no nvchecker config for: {name}")
                print(
                    f"Skipping selected package without nvchecker config: {name}",
                    file=sys.stderr,
                )
            else:
                dirs.append(path)
        if not dirs:
            print(
                f"No nvchecker-enabled packages are selected in {selection}.",
                file=sys.stderr,
            )
    else:
        try:
            # find -type f does not descend through a symlinked recipe directory.
            if not os.path.islink(root):
                with os.scandir(root) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        with os.scandir(entry.path) as files:
                            for f in files:
                                if f.name == ".nvchecker.toml" and f.is_file(
                                    follow_symlinks=False
                                ):
                                    dirs.append(Path(entry.path))
            dirs.sort(key=lambda p: locale.strxfrm(str(p / ".nvchecker.toml")))
        except OSError:
            raise ValueError(
                f"unable to enumerate nvchecker configurations in: {root}"
            ) from None
        if not dirs:
            raise ValueError("no nvchecker-enabled packages found")
    for path in dirs:
        if any((path / name).is_symlink() for name in ("PKGBUILD", ".nvchecker.toml")):
            raise ValueError(f"refusing symlinked recipe inputs: {path}")
    return dirs


def version_order(left: str, right: str, comparator: Callable = pyalpm.vercmp) -> int:
    try:
        result = comparator(left, right)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        raise ValueError(
            f"unable to compare package versions: {left} and {right}"
        ) from exc
    if type(result) is not int or result not in (-1, 0, 1):
        raise ValueError(f"invalid vercmp result for {left} and {right}")
    return result


def published_versions(database: str) -> dict[str, list[str]]:
    versions = {}
    aliases = {}
    if not database or not Path(database).exists():
        return {}
    try:
        entries = subprocess.check_output(
            ["bsdtar", "-tf", database], stderr=subprocess.DEVNULL
        ).splitlines()
        desc = [name for name in entries if name.endswith(b"/desc")]
        if not desc:
            return {}
        data = subprocess.check_output(
            ["bsdtar", "-xOf", database, *desc], stderr=subprocess.DEVNULL
        )
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"unable to inspect repository database: {database}") from exc
    records = os.fsdecode(data).split("%NAME%\n")[1:]
    try:
        if len(records) != len(desc):
            raise ValueError
        for record in records:
            lines = record.splitlines()
            name = lines[0]
            version = lines[lines.index("%VERSION%") + 1]
            if not re.fullmatch(
                r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]*", name
            ) or not re.fullmatch(r"[^\s/]+", version):
                raise ValueError
            if name not in versions or version_order(version, versions[name]) == 1:
                versions[name] = version
            if "%PROVIDES%" in lines:
                for line in lines[lines.index("%PROVIDES%") + 1 :]:
                    if not line or line.startswith("%"):
                        break
                    req = parse_spec(line)
                    if req.version:
                        aliases.setdefault(req.name, []).append(req.version)
    except (IndexError, ValueError) as exc:
        raise ValueError(
            f"incomplete repository package metadata in: {database}"
        ) from exc
    for name, version in versions.items():
        aliases.setdefault(name, []).insert(0, version)
    return aliases


def recipe_facts(path: Path, arch: str) -> Recipe:
    info = path / ".SRCINFO"
    data = (
        info.read_bytes()
        if info.is_file()
        else subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=path)
    )
    return parse_recipe(str(path), os.fsdecode(data), arch, locale.strxfrm)


def local_match(recipe: Recipe, req: Requirement) -> bool:
    if req.name in recipe.outputs:
        if not recipe.version:
            raise ValueError(f"missing version: {recipe.path}")
        if version_order(recipe.version, req.version) == 0:
            return True
    return any(
        alias.name == req.name
        and alias.op == "="
        and version_order(alias.version, req.version) == 0
        for alias in recipe.provides
    )


def available(stage: Path, original: Path, root: Path) -> bool:
    arch = os.environ.get("CARCH") or os.uname().machine
    current = recipe_facts(stage, arch)
    published = None
    catalog = None
    for req in current.requires:
        if req.op != "=":
            continue
        if req.name in current.outputs:
            if not current.version:
                raise ValueError("missing candidate version")
            if version_order(current.version, req.version) == 0:
                continue
            print(
                f"Deferred {original.name}: incompatible split-package dependency {req.raw}",
                file=sys.stderr,
            )
            return False
        if inspect_target(req.raw):
            continue
        if os.environ.get("REPO_DIR"):
            if published is None:
                published = published_versions(os.environ.get("REPO_DB", ""))
            if any(
                version_order(v, req.version) == 0 for v in published.get(req.name, ())
            ):
                continue
        if catalog is None:
            paths = sorted(
                (
                    p
                    for p in root.iterdir()
                    if not p.name.startswith(".") and (p / "PKGBUILD").is_file()
                ),
                key=lambda p: locale.strxfrm(p.name),
            )
            catalog = candidate_index(tuple(recipe_facts(p, arch) for p in paths))
        if any(
            local_match(r, req)
            for r in catalog.get(req.name, ())
            if r.path != str(original)
        ):
            continue
        print(
            f"Deferred {original.name}: exact dependency unavailable: {req.raw}",
            file=sys.stderr,
        )
        print(
            "  Existing PKGBUILD and .SRCINFO left unchanged; retry when the dependency is available.",
            file=sys.stderr,
        )
        return False
    return True


def original_bytes(target: Path) -> bytes | None:
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError(f"refusing non-regular recipe metadata: {target}")
    return target.read_bytes() if target.exists() else None


def publish(directory: Path, stage: Path, originals, original_mode: int) -> None:
    build, info = directory / "PKGBUILD", directory / ".SRCINFO"
    with ExitStack() as cleanup:

        def temporary(prefix, data, mode):
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix=prefix, delete=False
            ) as stream:
                path = Path(stream.name)
                cleanup.callback(path.unlink, missing_ok=True)
                stream.write(data)
                os.fchmod(stream.fileno(), mode)
            return path

        payload = (stage / "PKGBUILD").read_bytes()
        pending = temporary(
            ".PKGBUILD.update.", payload, stat.S_IMODE(build.stat().st_mode)
        )
        metadata = temporary(".SRCINFO.tmp.", (stage / ".SRCINFO").read_bytes(), 0o644)
        for target, saved in zip((build, info), originals):
            if target.is_symlink() or original_bytes(target) != saved:
                raise ValueError(f"recipe changed during update: {target}")
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".PKGBUILD.backup.", delete=False
        ) as stream:
            backup = Path(stream.name)
            try:
                stream.write(originals[0])
                stream.flush()
                os.fchmod(stream.fileno(), original_mode)
            except BaseException:
                backup.unlink(missing_ok=True)
                raise
        try:
            os.replace(pending, build)
            try:
                os.replace(metadata, info)
            except OSError:
                print(
                    f"error: unable to replace .SRCINFO: {directory}", file=sys.stderr
                )
                if not build.is_symlink() and build.read_bytes() == payload:
                    os.replace(backup, build)
                raise
        except BaseException:
            if backup.exists():
                print(
                    f"error: original PKGBUILD retained at: {backup}", file=sys.stderr
                )
            raise
        backup.unlink()


def quote_command_path(path: str) -> str:
    """Spell the runnable pathname like Bash printf %q in rebuild advice."""
    escapes = {
        "\a": r"\a",
        "\b": r"\b",
        "\t": r"\t",
        "\n": r"\n",
        "\v": r"\v",
        "\f": r"\f",
        "\r": r"\r",
        "\x1b": r"\E",
    }
    # Bash uses the current C library locale to classify printable characters.
    isprint = ctypes.CDLL(None).iswprint
    if any(not isprint(ord(c)) for c in path):
        parts = []
        for c in path:
            if c in escapes:
                parts.append(escapes[c])
            elif not isprint(ord(c)):
                parts.extend(f"\\{byte:03o}" for byte in os.fsencode(c))
            else:
                parts.append(("\\" if c in "'\\" else "") + c)
        return "$'" + "".join(parts) + "'"
    special = set(" \t\\'\"!$&()*,;<>?[]^`{|}")
    return "".join(
        ("\\" if c in special or (i == 0 and c in "#~") else "") + c
        for i, c in enumerate(path)
    )


def release(directory: Path, args: list[str], root: Path) -> int:
    helper = directory / "update-ffmpeg-ref.sh"
    if helper.is_file():
        rc = subprocess.run(
            ["pkgctl", "version", "check", "--verbose", directory], check=False
        ).returncode
        if rc == 2:
            print(f"Manual update required: {directory.name}")
            quoted = quote_command_path(str(helper))
            print(f"  Run: bash {quoted} --latest")
            print(
                "  This synchronizes the tracked version, source revision, checksums and .SRCINFO."
            )
            return 0
        return rc
    with tempfile.TemporaryDirectory(prefix="tmp.") as work:
        stage = Path(work) / "stage" / directory.name
        originals = tuple(
            original_bytes(directory / name) for name in ("PKGBUILD", ".SRCINFO")
        )
        mode = stat.S_IMODE((directory / "PKGBUILD").stat().st_mode)
        stage_recipe(directory, stage)
        rc = subprocess.run(["pkgctl", *args, stage], check=False).returncode
        if rc:
            print(
                f"error: update failed for {directory.name}; preserving existing metadata",
                file=sys.stderr,
            )
            return rc
        try:
            info = subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=stage)
        except subprocess.CalledProcessError:
            raise ValueError(
                f"failed to refresh .SRCINFO for: {directory.name}; preserving existing metadata"
            ) from None
        for key in ("pkgbase", "pkgver", "pkgrel", "pkgname"):
            if not re.search(rb"^\s*" + key.encode() + rb" = \S+", info, re.MULTILINE):
                raise ValueError(
                    f"invalid generated .SRCINFO (missing {key}): {directory.name}; preserving existing metadata"
                )
        (stage / ".SRCINFO").unlink(missing_ok=True)
        (stage / ".SRCINFO").write_bytes(info)
        try:
            if not available(stage, directory, root):
                return 0
        except InspectionError:
            raise
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            raise ValueError(
                f"unable to validate exact dependencies for {directory.name}; preserving existing metadata"
            ) from exc
        publish(directory, stage, originals, mode)
    return 0


def enabled(flag):
    return os.environ.get("usage_" + flag) == "true"


def list_outdated(args):
    with tempfile.TemporaryFile() as log:
        with subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        ) as child:
            # Keep both producer and capture status. Stream the native progress.
            copied = subprocess.run(
                ["tee", f"/proc/self/fd/{log.fileno()}"],
                stdin=child.stderr,
                stdout=sys.stderr,
                pass_fds=(log.fileno(),),
                check=False,
            )
            child.stderr.close()
            rc = child.wait()
        if copied.returncode:
            print(
                f"error: unable to capture full pkgctl output (tee exited {copied.returncode})",
                file=sys.stderr,
            )
            return copied.returncode
        if rc not in (0, 2):
            return rc
        log.seek(0)
        for line in log:
            plain = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", line)
            if match := re.match(rb"^\s*!\s+([^:]+): upgrade from version ", plain):
                print(match[1].decode(errors="replace"))
    return 0


def main() -> int:
    for key in ("PACKAGES_DIR", "PACKAGES_FILE"):
        if not os.environ.get(key):
            raise ValueError(f"{key} not set")
    root = os.environ["PACKAGES_DIR"]
    dirs = selected(
        root, os.environ["PACKAGES_FILE"], os.environ.get("usage_package", "")
    )
    if not dirs:
        return 0
    try:
        kinds = [bool(commit_names(d)) for d in dirs]
    except (OSError, TypeError, ValueError) as exc:
        print(f"error: version check: {exc}", file=sys.stderr)
        return 1
    verbose = enabled("verbose")
    if enabled("apply"):
        for flag in ("json", "list_outdated"):
            if enabled(flag):
                print(
                    f"error: --{flag.replace('_', '-')} cannot be combined with --apply",
                    file=sys.stderr,
                )
                return 2
        vcs = [d for d, k in zip(dirs, kinds) if k]
        if vcs:
            rc = check("apply", verbose or len(vcs) == 1, vcs)
            if rc:
                return rc
        args = ["version", "upgrade"]
        if verbose:
            args.append("--verbose")
        if enabled("no_update_checksums"):
            args.append("--no-update-checksums")
        rc = 0
        for d, k in zip(dirs, kinds):
            if not k:
                try:
                    rc = release(d, args, Path(root)) or rc
                except InspectionError as exc:
                    print(
                        f"error: {exc}; preserving existing metadata for {d.name}",
                        file=sys.stderr,
                    )
                    return 1
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    rc = 1
        return rc
    if enabled("no_update_checksums"):
        print("error: --no-update-checksums requires --apply", file=sys.stderr)
        return 2
    if any(kinds):
        mode = (
            "json"
            if enabled("json")
            else "list"
            if enabled("list_outdated")
            else "pretty"
        )
        return check(mode, verbose or len(dirs) == 1, dirs)
    args = ["pkgctl", "version", "check"]
    if verbose:
        args.append("--verbose")
    if enabled("json"):
        os.execvp("pkgctl", [*args, "--json", *dirs])
    if enabled("list_outdated"):
        return list_outdated([*args, *dirs])
    rc = subprocess.run([*args, *dirs], check=False).returncode
    return 0 if rc == 2 else rc


def interrupt(number, frame):
    raise SystemExit(128 + number)


if __name__ == "__main__":
    locale.setlocale(locale.LC_COLLATE, "")
    locale.setlocale(locale.LC_CTYPE, "")
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        result = main()
        sys.exit(result if result >= 0 else 128 - result)
    except (ValueError, OSError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
