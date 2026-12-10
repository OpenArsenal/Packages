# SPDX-FileCopyrightText: 2026 OpenArsenal Phase 6 contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Synchronize a Chromium codec recipe using its own nvchecker configuration.

Explicit-version updater commands remain available for manual overrides. This
entry point stages a complete latest-version update and never publishes partial
metadata or silently downgrades a browser or FFmpeg component.
"""

import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging import stage_recipe

COMPOSITE = {"chromium-ffmpeg", "vivaldi-ffmpeg"}
BROWSER_VERSION = r"[0-9]+(?:\.[0-9]+){3}"
FFMPEG_VERSION = r"[0-9]+(?:\.[0-9]+){1,2}"


def run(args, *, cwd=None, env=None, capture=False):
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        text=True,
        check=True,
        stdout=subprocess.PIPE if capture else None,
    )


def field(recipe, name):
    matches = re.findall(
        r"^" + re.escape(name) + r"=([^\n]+)$", recipe.read_text(), re.MULTILINE
    )
    if len(matches) != 1:
        raise ValueError(f"expected one {name} assignment in {recipe}")
    return matches[0]


def set_field(recipe, name, value):
    content, count = re.subn(
        r"^" + re.escape(name) + r"=[^\n]+$",
        f"{name}={value}",
        recipe.read_text(),
        flags=re.MULTILINE,
    )
    if count != 1:
        raise ValueError(f"expected one {name} assignment in {recipe}")
    recipe.write_text(content)


def validate(version, pattern, label):
    if not isinstance(version, str) or not re.fullmatch(pattern, version):
        raise ValueError(f"invalid {label} version: {version!r}")
    return version


def compare(new, old, label):
    order = run(["vercmp", new, old], capture=True).stdout.strip()
    if order not in {"-1", "0", "1"}:
        raise ValueError(f"invalid vercmp result for {label}")
    if order == "-1":
        raise ValueError(f"refusing to downgrade {label}: {old} -> {new}")
    return int(order)


def latest(directory, names):
    # Same configuration and keyfile convention as pkgctl. Only accept
    # successful, unambiguous results for the requested entries.
    config = directory / ".nvchecker.toml"
    args = ["nvchecker", "--file", str(config), "--logger", "json"]
    keyfile = (
        Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
        / "nvchecker/keyfile.toml"
    )
    if keyfile.is_file():
        args += ["--keyfile", str(keyfile)]
    result = subprocess.run(
        args,
        cwd=directory,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=120,
    )
    if result.returncode:
        raise ValueError(
            f"nvchecker failed (exit {result.returncode}); no files changed"
        )
    versions = {}
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("level") == "error":
            raise ValueError("nvchecker reported an upstream error; no files changed")
        name = event.get("name")
        if name in names and event.get("event") in {"updated", "up-to-date"}:
            version = event.get("version")
            if name in versions and versions[name] != version:
                raise ValueError(f"conflicting nvchecker results for {name}")
            versions[name] = version
    if set(versions) != set(names):
        raise ValueError(
            "missing nvchecker results: "
            + ", ".join(sorted(set(names) - versions.keys()))
        )
    return versions


def metadata(text, key):
    matches = re.findall(r"^\s*" + re.escape(key) + r" = (\S+)\s*$", text, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f"invalid generated .SRCINFO ({key})")
    return matches[0]


class Terminated(KeyboardInterrupt):
    """Unwind publication and report recovery material on SIGTERM."""


def terminate(_number, _frame):
    raise Terminated


def install_pair(directory, recipe, info, original):
    # Prepare replacements on the destination filesystem. Check for concurrent
    # edits, retain the original modes, and roll back if the second rename fails.
    targets = [directory / "PKGBUILD", directory / ".SRCINFO"]
    payloads = [recipe.read_bytes(), info.encode()]
    pending = []
    backups = []
    preserve_backups = False
    try:
        for target, data, saved in zip(targets, payloads, original):
            if (
                target.is_symlink()
                or (target.read_bytes() if target.exists() else None) != saved
            ):
                raise ValueError(f"recipe changed during update: {target}")
            mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
            for data_to_write, files in ((data, pending), (saved, backups)):
                if data_to_write is None:
                    files.append(None)
                    continue
                with tempfile.NamedTemporaryFile(
                    dir=directory, prefix=f".{target.name}.codec-", delete=False
                ) as stream:
                    files.append(Path(stream.name))
                    stream.write(data_to_write)
                    os.fchmod(stream.fileno(), mode)
        preserve_backups = True
        try:
            os.replace(pending[0], targets[0])
            try:
                os.replace(pending[1], targets[1])
            except OSError:
                if targets[0].is_symlink() or targets[0].read_bytes() != payloads[0]:
                    raise ValueError(f"recipe changed during rollback: {targets[0]}")
                os.replace(backups[0], targets[0])
                preserve_backups = False
                raise
            preserve_backups = False
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            if preserve_backups:
                saved = ", ".join(str(path) for path in backups if path is not None)
                message = f"recipe replacement incomplete; recovery copies retained at: {saved}"
                if isinstance(exc, KeyboardInterrupt):
                    # The interrupted rename may already have happened.
                    print(f"error: {message}", file=sys.stderr)
                else:
                    raise ValueError(message) from exc
            raise
    finally:
        try:
            for path in pending + ([] if preserve_backups else backups):
                if path is not None:
                    path.unlink(missing_ok=True)
        except (KeyboardInterrupt, OSError):  # fmt: skip
            remaining = [str(path) for path in backups if path and path.exists()]
            if remaining:
                print(
                    f"error: recovery copies retained at: {', '.join(remaining)}",
                    file=sys.stderr,
                )
            raise


def sync(directory):
    name = directory.name
    if name not in COMPOSITE:
        raise ValueError(f"unsupported codec recipe: {name}")
    if not (directory / "PKGBUILD").is_file():
        raise ValueError("missing PKGBUILD")
    files = [directory / "PKGBUILD", directory / ".SRCINFO"]
    if any(path.is_symlink() for path in files):
        raise ValueError("refusing symlinked recipe metadata")
    original = [path.read_bytes() if path.exists() else None for path in files]
    names = {name}
    if name == "vivaldi-ffmpeg":
        names.update({name + ":vivaldi", name + ":codec-series"})
    with tempfile.TemporaryDirectory(prefix="codec-sync-") as work:
        work = Path(work)
        stage = work / name
        stage_recipe(directory, stage)
        recipe = stage / "PKGBUILD"
        versions = latest(stage, names)
        target = versions[name]
        expected_parts = 3 if name == "vivaldi-ffmpeg" else 2
        if not isinstance(target, str) or len(target.split("_")) != expected_parts:
            raise ValueError(f"invalid combined version: {target!r}")
        ffmpeg, chromium, *series = target.split("_")
        ffmpeg = validate(ffmpeg, FFMPEG_VERSION, "FFmpeg")
        chromium = validate(chromium, BROWSER_VERSION, "Chromium")
        old_ffmpeg = validate(
            field(recipe, "_ffmpeg_pkgver"), FFMPEG_VERSION, "local FFmpeg"
        )
        old_chromium = validate(
            field(recipe, "_chromium_version"), BROWSER_VERSION, "local Chromium"
        )
        ffmpeg_order = compare(ffmpeg, old_ffmpeg, "FFmpeg")
        chromium_order = compare(chromium, old_chromium, "Chromium")
        if ffmpeg.split(".")[0] != old_ffmpeg.split(".")[0]:
            raise ValueError(
                "FFmpeg major changed; review codec ABI and patches manually"
            )
        if ffmpeg.split(".")[:2] != old_ffmpeg.split(".")[:2]:
            raise ValueError(
                "FFmpeg maintenance series changed; review the Chromium patches manually"
            )
        order = max(ffmpeg_order, chromium_order)
        old = old_ffmpeg + "_" + old_chromium
        major = ""
        if name == "vivaldi-ffmpeg":
            major = validate(series[0], r"[0-9]+\.[0-9]+", "Vivaldi series")
            browser_series = validate(
                versions[name + ":vivaldi"], r"[0-9]+\.[0-9]+", "Vivaldi"
            )
            codec_series = validate(
                versions[name + ":codec-series"], r"[0-9]+\.[0-9]+", "Arch codec series"
            )
            if major != browser_series or major != codec_series:
                raise ValueError(
                    f"Vivaldi {browser_series} and Arch codecs for {codec_series} are not synchronized; "
                    "refusing to change the recipe"
                )
            old_major = validate(
                field(recipe, "_vivaldi_major_version"),
                r"[0-9]+\.[0-9]+",
                "local Vivaldi",
            )
            order = max(order, compare(major, old_major, "Vivaldi"))
            old += "_" + old_major
        try:
            update_reference(chromium, str(recipe), major)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            # Report the public command that failed, as in the wrapper contract.
            invocation = [
                "bash",
                str(directory / "update-ffmpeg-ref.sh"),
                chromium,
                str(recipe),
            ]
            if major:
                invocation.append(major)
            raise subprocess.CalledProcessError(1, invocation) from exc
        set_field(recipe, "_ffmpeg_pkgver", ffmpeg)
        ref = validate(
            field(recipe, "_chromium_ffmpeg_ref"),
            r"[0-9a-f]{40}",
            "FFmpeg source revision",
        )

        # Isolate source downloads from shared caches. Never publish a partial
        # checksum update.
        sources = work / "sources"
        sources.mkdir()
        env = dict(os.environ, SRCDEST=str(sources))
        if order > 0:
            set_field(recipe, "pkgrel", "1")
        run(["updpkgsums"], cwd=stage, env=env)
        if order == 0 and recipe.read_bytes() != original[0]:
            release = validate(
                field(recipe, "pkgrel"), r"[0-9]+(?:\.[0-9]+)?", "pkgrel"
            )
            parts = release.split(".")
            parts[-1] = str(int(parts[-1]) + 1)
            set_field(recipe, "pkgrel", ".".join(parts))
        info = run(
            ["makepkg", "--printsrcinfo"], cwd=stage, env=env, capture=True
        ).stdout
        if (
            metadata(info, "pkgbase") != name
            or metadata(info, "pkgname") != name
            or metadata(info, "pkgver") != target
            or metadata(info, "pkgrel") != field(recipe, "pkgrel")
            or ref not in info
        ):
            raise ValueError(
                "generated .SRCINFO does not match the codec version and source revision"
            )
        if recipe.read_bytes() == original[0] and info.encode() == original[1]:
            print(f"{name}: already synchronized ({target})")
            return
        install_pair(directory, recipe, info, original)
        print(f"{name}: synchronized {old} -> {target}; PKGBUILD and .SRCINFO updated")


USAGE = """usage: update-ffmpeg-ref.sh <chromium-version> [PKGBUILD] [vivaldi-major-version]

Resolve Chromium's third_party/ffmpeg commit for the supplied Chromium tag,
then update _chromium_version and _chromium_ffmpeg_ref in the PKGBUILD.

If the exact Chromium tag is not public, the resolver falls back to the nearest
lower patch tag on the same Chromium branch. This handles Vivaldi ESR builds
whose reported Chromium version can be ahead of Chromium's public src.git tags.

examples:
  ./update-ffmpeg-ref.sh 148.0.7778.221
  ./update-ffmpeg-ref.sh 148.0.7778.221 path/to/PKGBUILD
  ./update-ffmpeg-ref.sh 149.0.7800.0 PKGBUILD 8.1"""


def deps_url(version: str) -> str:
    return f"https://chromium.googlesource.com/chromium/src.git/+/refs/tags/{version}/DEPS?format=TEXT"


def download_deps(version: str) -> bytes | None:
    url = deps_url(version)
    error = f"could not fetch Chromium DEPS for {version}\nchecked: {url}"
    with tempfile.NamedTemporaryFile(prefix="tmp.") as body:
        result = subprocess.run(
            ["curl", "-sS", "-L", "-w", "%{http_code}", "-o", body.name, url],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode:
            raise ValueError(error)
        if result.stdout == b"404":
            return None
        if not re.fullmatch(rb"2[0-9][0-9]", result.stdout):
            raise ValueError(error)
        decoded = subprocess.run(
            ["base64", "-d"],
            stdin=body,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if decoded.returncode:
            raise ValueError(error)
        return decoded.stdout


REVISION = re.compile(
    rb"""^\s*['"]ffmpeg_revision['"]\s*:\s*['"]([0-9a-f]{40})['"]|^.*['"]src/third_party/ffmpeg['"].*@['"]([0-9a-f]{40})['"]""",
    re.MULTILINE,
)


def resolve(chromium: str) -> tuple[str, str]:
    branch, patch = chromium.rsplit(".", 1)
    # The old shell arithmetic interpreted a zero-prefixed patch as octal.
    # Preserve the public tag sequence for explicitly supplied padded versions.
    radix = 8 if patch.startswith("0") else 10
    try:
        first = int(patch, radix)
    except ValueError:
        print(
            f'((: {patch}: value too great for base (error token is "{patch}")',
            file=sys.stderr,
        )
        first = -1
    for number in range(first, -1, -1):
        candidate = f"{branch}.{number}"
        deps = download_deps(candidate)
        if deps is None:
            continue
        match = REVISION.search(deps)
        if not match:
            raise ValueError(
                f"could not resolve ffmpeg_revision for Chromium {candidate}\nchecked: {deps_url(candidate)}"
            )
        if candidate != chromium:
            print(
                f"warning: Chromium tag {chromium} was not public; using DEPS from nearest lower public tag {candidate}",
                file=sys.stderr,
            )
        return (match[1] or match[2]).decode(), candidate
    raise ValueError(
        f"could not fetch Chromium DEPS for {chromium} or any lower patch tag on {branch}.x\nfirst checked: {deps_url(chromium)}\nlast checked: {deps_url(branch + '.0')}"
    )


def update_reference(chromium: str, filename: str, series: str) -> None:
    target = Path(filename)
    if not target.is_file():
        raise ValueError(f"PKGBUILD not found: {filename}")
    ref, public = resolve(chromium)
    content = target.read_bytes()
    fields = {"_chromium_version": chromium, "_chromium_ffmpeg_ref": ref}
    if series:
        fields["_vivaldi_major_version"] = series
    for name, value in fields.items():
        content, count = re.subn(
            rb"^" + name.encode() + rb"=[^\n]*",
            f"{name}={value}".encode(),
            content,
            flags=re.MULTILINE,
        )
        if not count:
            raise ValueError(f"could not find {name}= in {filename}")
    comment = f"# Chromium {chromium} third_party/ffmpeg submodule commit"
    if public != chromium:
        comment += f"; DEPS resolved from public tag {public}"
    content = re.sub(
        rb"^# Chromium .* third_party/ffmpeg submodule commit[^\n]*",
        (comment + ".").encode(),
        content,
        flags=re.MULTILINE,
    )
    # The manual updater replaces the directory entry with a private file,
    # including when the original name is a symlink to a regular file.
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(content if content.endswith(b"\n") else content + b"\n")
            stream.flush()
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    print(
        f"Updated {filename}:\n  _chromium_version={chromium}\n  _chromium_ffmpeg_ref={ref}"
    )
    if public != chromium:
        print(f"  DEPS resolved from Chromium public tag {public}")
    if series:
        print(f"  _vivaldi_major_version={series}")
    print(
        "\nRun updpkgsums next so the sigs.base64 checksum tracks the new ffmpeg ref.",
        flush=True,
    )


def main(directory: Path, args: list[str]) -> int:
    if args[:1] == ["--latest"]:
        if len(args) != 1:
            print("usage: updater --latest", file=sys.stderr)
            return 2
        signal.signal(signal.SIGTERM, terminate)
        try:
            sync(directory.resolve())
            return 0
        except Terminated:
            return 143
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"error: codec update: {exc}", file=sys.stderr)
            return 1
    if not args or args[0] in {"", "-h", "--help"}:
        print(USAGE, file=sys.stderr)
        return 0 if args and args[0] else 2
    chromium, filename, series = (args + ["", ""])[:3]
    if not re.fullmatch(BROWSER_VERSION, chromium):
        print(
            f"error: invalid Chromium version: {chromium}\nexpected format like: 148.0.7778.221",
            file=sys.stderr,
        )
        return 2
    if series and not re.fullmatch(r"[0-9]+\.[0-9]+", series):
        print(
            f"error: invalid Vivaldi major version: {series}\nexpected format like: 8.0",
            file=sys.stderr,
        )
        return 2
    try:
        update_reference(chromium, filename or "PKGBUILD", series)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
