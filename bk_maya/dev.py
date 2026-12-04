# ##### BEGIN GPL LICENSE BLOCK #####
#
#  This program is free software; you can redistribute it and/or
#  modify it under the terms of the GNU General Public License
#  as published by the Free Software Foundation; either version 2
#  of the License, or (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program; if not, write to the Free Software Foundation,
#  Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301, USA.
#
# ##### END GPL LICENSE BLOCK #####
# type: ignore

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from datetime import datetime, timezone

# ── Release channels ──────────────────────────────────────────────────────────
# These mirror bk_maya/_version.py. Keep the strings in sync.
CHANNEL_STABLE = "stable"
CHANNEL_ALPHA = "alpha"
CHANNEL_DEV = "dev"

# ── Client source (see blendkit_client_build / download_client_release) ─────
# The Go client lives in its own repository, embedded here as the ``bk_client``
# submodule (see .gitmodules). Its Go sources are at ``bk_client/client`` and its
# version is ``bk_client/client/VERSION``. The submodule's own ``dev.py build``
# cross-compiles every platform and bundles the binaries + tools + icons into a
# single ``bk_client.zip`` release archive.
#
# Build policy:
#   • ``build``   (local / debug) delegates the compile to the submodule's
#     ``dev.py`` and unpacks the resulting ``bk_client.zip`` into the add-on, so
#     client changes are exercised end-to-end. Binaries are UNSIGNED.
#   • ``release`` downloads the *signed* ``bk_client.zip`` published on the
#     bk_client GitHub releases (https://github.com/BlenderKit/bk_client),
#     because code-signing/notarization happens in that repo's CI. Pass
#     ``--client-build <bk_client.zip>`` (or ``$BLENDKIT_CLIENT_BINARIES``) to use
#     a locally downloaded signed bundle instead of hitting the network.
# The env-var lets CI inject a path without changing the command line.
CLIENT_BINARIES_ENV = "BLENDKIT_CLIENT_BINARIES"

# bk_client GitHub release the ``release`` command pulls signed binaries from.
CLIENT_RELEASE_REPO = "BlenderKit/bk_client"
CLIENT_RELEASE_ASSET = "bk_client.zip"

# Location of the bk_client submodule and its Go client sources.
CLIENT_SUBMODULE_DIR = "bk_client"
CLIENT_SRC_DIR = os.path.join(CLIENT_SUBMODULE_DIR, "client")

# Pure-Python packages to vendor into lib/.
# Both qtpy and packaging ship as py3-none-any wheels, so a single download
# covers all platforms (Windows, macOS, Linux) and all architectures.
VENDOR_PACKAGES = [
    "qtpy",
    "packaging",  # required by qtpy
    "requests",  # HTTP client used by core/ and api/
]

# Python build targets. Maya ships different interpreters per release
# (Maya 2023 = 3.9, Maya 2024–2027 = 3.11) and some pure-Python deps drop old
# Pythons in newer versions (e.g. requests 2.34.x needs 3.10+, so 3.9 resolves
# to 2.32.x). Each target vendors versions compatible with its interpreter and
# produces a separately named zip. ``pip download --python-version`` lets the
# resolver honour every candidate's ``Requires-Python`` from a single 3.11 venv.
#   label: (zip filename suffix, pip --python-version value or None)
PYTHON_BUILD_TARGETS = {
    "current": ("", None),  # whatever the running interpreter resolves; no suffix
    "3.9": ("-py39", "3.9"),  # Maya 2023
    "3.11": ("-py311", "3.11"),  # Maya 2024–2027
}

# Absolute path to the vendored lib/ directory. Anchored to this file's location
# (this script lives in the ``bk_maya/`` package dir) rather than the current
# working directory, so vendoring always targets ``bk_maya/lib`` no matter where
# the command is invoked from. A cwd-relative path here previously produced a
# stray ``bk_maya/bk_maya/lib`` when run from inside the package folder.
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")


def vendor_packages(
    lib_dir: str,
    packages: list[str] = VENDOR_PACKAGES,
    python_version: str | None = None,
) -> None:
    """Download pure-Python wheels and extract them into *lib_dir*.

    Uses ``pip download --no-deps --only-binary=:all:`` so only pre-built
    wheels are accepted. Because qtpy and packaging are pure Python the wheels
    are tagged ``py3-none-any`` and are identical on every platform/arch, so
    one vendoring pass covers Windows, macOS and Linux for both x86_64 and
    arm64.

    When *python_version* is given (e.g. ``"3.9"``) it is passed to pip's
    ``--python-version`` so the resolver picks the newest release each package
    still supports on that interpreter (e.g. requests 2.32.x for 3.9 instead of
    the 3.10+-only 2.34.x). This runs fine from the 3.11 dev venv.
    """
    label = python_version or "current interpreter"
    print(f"Vendoring {packages} into {lib_dir} (python {label}) ...")
    os.makedirs(lib_dir, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        download_cmd = [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--no-deps",
            "--only-binary=:all:",
        ]
        if python_version is not None:
            download_cmd += ["--python-version", python_version]
        download_cmd += ["--dest", tmp, *packages]
        subprocess.run(download_cmd, check=True)

        for whl_name in sorted(os.listdir(tmp)):
            if not whl_name.endswith(".whl"):
                continue
            whl_path = os.path.join(tmp, whl_name)
            with zipfile.ZipFile(whl_path) as zf:
                for member in zf.namelist():
                    # Skip wheel metadata — we only want importable Python files.
                    if ".dist-info/" in member or member.endswith(".dist-info"):
                        continue
                    zf.extract(member, lib_dir)
            print(f"  Extracted {whl_name}")

    print(f"Vendoring complete: {lib_dir}")


def read_client_version() -> str:
    """Read the client version (e.g. ``1.11.0``) from the submodule VERSION file."""
    version_file = os.path.join(CLIENT_SRC_DIR, "VERSION")
    if not os.path.isfile(version_file):
        print(
            f"error: {version_file} not found. Is the bk_client submodule checked out?\n"
            "        Run: git submodule update --init --recursive"
        )
        exit(1)
    with open(version_file) as f:
        return f.read().strip()


def _read_bundle_version(zf: zipfile.ZipFile) -> str:
    """Return the ``vX.Y.Z`` version recorded inside a ``bk_client.zip`` bundle.

    The bundle carries its own ``VERSION`` file (and ``manifest.json``) so the
    packaged version follows the actual binaries, not whatever the submodule
    happens to be checked out at.
    """
    names = set(zf.namelist())
    for candidate in ("client/VERSION", "VERSION"):
        if candidate in names:
            return "v" + zf.read(candidate).decode("utf-8").strip()
    raise RuntimeError(f"{CLIENT_RELEASE_ASSET} is missing a VERSION file")


def _unpack_client_bundle(zip_path: str, client_dir: str) -> str:
    """Unpack a ``bk_client.zip`` release bundle into the packaged client layout.

    The archive nests everything under a top-level ``client/`` directory. We
    flatten that root and drop the whole payload inside the versioned folder the
    runtime looks in (see ``core/client_lib.py`` and ``scripts/bg_download.py``)::

        client/vX.Y.Z/bk_client-<platform>
        client/vX.Y.Z/tools/ , icons/ , docs/
        client/vX.Y.Z/VERSION , manifest.json

    Returns the detected client version (``vX.Y.Z``).
    """
    with zipfile.ZipFile(zip_path) as zf:
        version = _read_bundle_version(zf)
        version_dir = os.path.join(client_dir, version)
        os.makedirs(version_dir, exist_ok=True)
        for member in zf.infolist():
            if member.is_dir():
                continue
            rel = member.filename
            if rel.startswith("client/"):
                rel = rel[len("client/") :]
            if not rel:
                continue
            # Everything lands inside the versioned folder.
            target = os.path.join(version_dir, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            # Zip archives drop the executable bit; restore it on unix binaries
            # (the platform binaries sit directly in the versioned folder). Use
            # stat constants rather than an octal literal so this reads clearly
            # and avoids a false-positive permissive-chmod lint (S103/B103).
            if os.path.dirname(target) == version_dir and not target.endswith((".exe", ".json")) and rel != "VERSION":
                os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)  # noqa: S103
    return version


def blendkit_client_build(abs_build_dir: str) -> str:
    """Build the client locally and unpack its release bundle into the add-on.

    Delegates the cross-platform compile to the ``bk_client`` submodule's own
    ``dev.py`` (which also bundles the tools + icons into ``bk_client.zip``),
    then unpacks that bundle into ``<addon>/client`` — the very same layout a
    downloaded signed release produces (see :func:`download_client_release`).
    Used by the local/debug ``build`` command; the binaries it produces are
    UNSIGNED. Returns the unpacked client version (``vX.Y.Z``).
    """
    client_dir = os.path.join(abs_build_dir, "client")
    client_version = read_client_version()
    result = subprocess.run(
        [sys.executable, "dev.py", "build", "--out", client_dir],
        cwd=CLIENT_SUBMODULE_DIR,
    )
    if result.returncode != 0:
        print("Client build failed")
        sys.exit(1)

    zip_path = os.path.join(client_dir, f"v{client_version}", CLIENT_RELEASE_ASSET)
    if not os.path.isfile(zip_path):
        print(f"error: expected client bundle {zip_path} not found after build.")
        sys.exit(1)
    version = _unpack_client_bundle(zip_path, client_dir)
    os.remove(zip_path)
    print(f"Blendkit-Client {version} built and unpacked into {client_dir}")
    return version


def _github_headers() -> dict:
    """Headers for GitHub API/download requests (honours ``$GITHUB_TOKEN``)."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "bk_maya-dev",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def read_client_version_pin() -> str:
    """Read the pinned Client version from ``bk_maya/core/global_vars.py``.

    The pin is the MINOR series (e.g. ``v1.11``); a full ``vX.Y.Z`` is also
    accepted. Parsed with a regex so this script has no import-time dependency
    on the package (which pulls in Qt / Maya modules).
    """
    global_vars_py = os.path.join("bk_maya", "core", "global_vars.py")
    with open(global_vars_py, encoding="utf-8") as f:
        match = re.search(r'^CLIENT_VERSION\s*[:=].*?"([^"]+)"', f.read(), re.MULTILINE)
    if not match:
        raise RuntimeError(f"Could not find CLIENT_VERSION in {global_vars_py}")
    return match.group(1)


def resolve_client_release_tag(pin: str) -> str:
    """Resolve a version pin to an exact published bk_client release tag.

    - ``vX.Y``   -> the newest published ``vX.Y.Z`` release (bk_client auto-bumps
      the patch on each merge, so this tracks the latest patch of the series).
    - ``vX.Y.Z`` -> that exact tag.
    """
    parts = pin.lstrip("v").split(".")
    if len(parts) >= 3:
        return f"v{'.'.join(parts[:3])}"

    major, minor = parts[0], parts[1]
    pattern = re.compile(rf"^v{re.escape(major)}\.{re.escape(minor)}\.(\d+)$")
    api_url = f"https://api.github.com/repos/{CLIENT_RELEASE_REPO}/releases?per_page=100"
    request = urllib.request.Request(api_url, headers=_github_headers())
    with urllib.request.urlopen(request) as response:
        releases = json.load(response)

    matches = []
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        m = pattern.match(rel.get("tag_name", ""))
        if m:
            matches.append((int(m.group(1)), rel["tag_name"]))
    if not matches:
        raise RuntimeError(f"No published {CLIENT_RELEASE_REPO} release found for series v{major}.{minor}.*")
    matches.sort()
    return matches[-1][1]


def write_resolved_client_version(client_dir: str, version: str) -> None:
    """Bake the exact resolved Client version into the bundle for the runtime.

    ``core/client_lib.py:_detect_client_version`` reads ``client/RESOLVED_VERSION``
    to locate the ``client/vX.Y.Z/<binary>`` folder on user machines, instead of
    scanning for the newest folder.
    """
    os.makedirs(client_dir, exist_ok=True)
    tag = version if version.startswith("v") else f"v{version}"
    with open(os.path.join(client_dir, "RESOLVED_VERSION"), "w", encoding="utf-8") as f:
        f.write(f"{tag}\n")
    print(f"Wrote client/RESOLVED_VERSION = {tag}")


def download_client_release(client_dir: str, tag: str | None = None) -> str:
    """Download the signed ``bk_client.zip`` from the bk_client GitHub releases.

    When *tag* is omitted, the pinned minor series (``CLIENT_VERSION`` in
    ``bk_maya/core/global_vars.py``) is resolved to the newest published
    ``vX.Y.Z`` release. Fetches the ``bk_client.zip`` asset of that release and
    unpacks it into *client_dir*. This is how ``release`` ships correctly
    code-signed/notarized binaries — signing happens in the bk_client repo's CI,
    so we never sign locally. See
    https://github.com/BlenderKit/bk_client/releases.

    Returns the unpacked client version (``vX.Y.Z``).
    """
    if not tag:
        pin = read_client_version_pin()
        tag = resolve_client_release_tag(pin)
        print(f"Client pin {pin} resolved to release {tag}")
    api_url = f"https://api.github.com/repos/{CLIENT_RELEASE_REPO}/releases/tags/{tag}"

    print(f"Fetching bk_client release metadata: {api_url}")
    request = urllib.request.Request(api_url, headers=_github_headers())
    with urllib.request.urlopen(request) as response:
        release = json.load(response)

    asset_url = None
    for asset in release.get("assets", []):
        if asset.get("name") == CLIENT_RELEASE_ASSET:
            asset_url = asset.get("browser_download_url")
            break
    if not asset_url:
        published = release.get("tag_name", tag or "latest")
        print(
            f"error: bk_client release '{published}' has no {CLIENT_RELEASE_ASSET} asset yet.\n"
            f"       Publish a zipped release, or pass --client-build <bk_client.zip> "
            "with a locally downloaded signed bundle."
        )
        sys.exit(1)

    os.makedirs(client_dir, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = os.path.join(tmp, CLIENT_RELEASE_ASSET)
        print(f"Downloading {asset_url}")
        request = urllib.request.Request(asset_url, headers=_github_headers())
        with urllib.request.urlopen(request) as response, open(zip_path, "wb") as fh:
            shutil.copyfileobj(response, fh)
        version = _unpack_client_bundle(zip_path, client_dir)
    print(f"Blendkit-Client {version} downloaded and unpacked into {client_dir}")
    return version


def install_local_client_bundle(bundle_path: str, client_dir: str) -> str:
    """Unpack a locally downloaded signed ``bk_client.zip`` into *client_dir*.

    *bundle_path* may point either at the ``bk_client.zip`` file itself or at a
    directory that contains it. The extracted binaries are verified afterwards so
    a mis-signed bundle fails the release early.

    Returns the unpacked client version (``vX.Y.Z``).
    """
    if os.path.isdir(bundle_path):
        candidate = os.path.join(bundle_path, CLIENT_RELEASE_ASSET)
        if os.path.isfile(candidate):
            bundle_path = candidate
    if not os.path.isfile(bundle_path):
        print(
            f"error: local client bundle {bundle_path} not found "
            f"(expected a {CLIENT_RELEASE_ASSET} file or a directory containing it)."
        )
        sys.exit(1)

    os.makedirs(client_dir, exist_ok=True)
    version = _unpack_client_bundle(bundle_path, client_dir)
    verify_client_binaries(os.path.join(client_dir, version))
    print(f"Blendkit-Client {version} installed from {bundle_path}")
    return version


def verify_client_binaries(binaries_path: str):
    """Verify client binaries that they were signed correctly.
    - osslsigncode needs to be on PATH (https://github.com/mtrojnar/osslsigncode)
    -
    """
    print("===== VERIFYING CLIENT BINARIES =====")
    signatures_ok = True
    files = os.listdir(binaries_path)
    client_files = [f for f in files if f.startswith("bk_client")]
    for file_name in client_files:
        print(f"\n\n==={file_name}")
        file_path = os.path.join(binaries_path, file_name)
        expected = ""

        # WINDOWS
        if file_path.endswith(".exe"):
            process = subprocess.Popen(
                ["osslsigncode", "verify", "-in", file_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output, error = process.communicate()
            # print(f"out:{output}, err:{error}")
            stdout = str(output)
            if (
                "CN=Blender Kit s.r.o." in stdout
                and "O=Blender Kit s.r.o." in stdout
                and "L=Prague" in stdout
                and "ST=Prague" in stdout
                and "C=CZ" in stdout
            ):
                print(">>> OK!")
            elif expected in str(error):
                print(">>> WARNING")
            else:
                print(">>> ERROR")
                signatures_ok = False
            continue

        # MACOS
        if "macos" in file_path:
            # validate codesigning
            process = subprocess.Popen(
                ["codesign", "--verify", "-vvvv", file_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output, error = process.communicate()
            print(f"out:{output}, err:{error}")
            expected = "satisfies its Designated Requirement"
            if expected in str(output) or expected in str(error):
                print(">>> OK on codesigning")
            else:
                print(">>> ERROR on codesigning")
                signatures_ok = False

            # validate notarization
            process = subprocess.Popen(
                ["spctl", "--assess", "-vvv", "--ignore-cache", file_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output, error = process.communicate()
            print(f"out:{output}, err:{error}")
            expected = "origin=Developer ID Application: Blender Kit s.r.o. (A839AY9877)"
            if expected in str(output):
                print(">>> OK notarization!")
            elif expected in str(error):
                print(">>> WARNING notarization")
            else:
                print(">>> ERROR notarization")
                signatures_ok = False

            continue

    if not signatures_ok:
        print("\n>>>>> Verification failed for one or more files, exiting.")
        exit(1)

    print("\n>>>>> Verification OK for all files!\n\n")


# ── Versioning ────────────────────────────────────────────────────────────────


def read_base_version() -> str:
    """Read ``BASE_VERSION`` (major.minor) from ``bk_maya/_version.py``.

    Parsed textually so this script has no import-time dependency on the
    package itself (and works regardless of the current working directory's
    sys.path).
    """
    version_py = os.path.join("bk_maya", "_version.py")
    with open(version_py, encoding="utf-8") as fh:
        text = fh.read()
    match = re.search(r'^BASE_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"BASE_VERSION not found in {version_py}")
    return match.group(1)


def compute_version(channel: str, explicit: str | None = None) -> str:
    """Return the full version string for this build.

    Scheme: ``major.minor.YYMMDDHHmm`` with a ``-alpha`` suffix on the alpha
    channel. Pass *explicit* to override entirely (e.g. a hand-cut tag).
    """
    if explicit:
        return explicit
    base = read_base_version()
    stamp = datetime.now(timezone.utc).strftime("%y%m%d%H%M")
    version = f"{base}.{stamp}"
    if channel == CHANNEL_ALPHA:
        version += "-alpha"
    return version


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()
    except Exception:
        return ""


def write_build_version(addon_build_dir: str, version: str, channel: str) -> None:
    """Write the generated ``_build_version.py`` into the *built* package.

    Only the build output is touched — the source tree stays clean. At runtime
    ``bk_maya/_version.py`` imports this file to report the exact version.
    """
    target = os.path.join(addon_build_dir, "bk_maya", "_build_version.py")
    build_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content = (
        "# Generated by bk_maya/dev.py at build time — DO NOT EDIT.\n"
        f'VERSION = "{version}"\n'
        f'CHANNEL = "{channel}"\n'
        f'BUILD_TIME = "{build_time}"\n'
        f'GIT_COMMIT = "{_git_commit()}"\n'
    )
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(content)
    print(f"Stamped version {version} (channel={channel}) -> {target}")


# ── Install instructions shipped inside the zip ───────────────────────────────
# Hardcoded here and written verbatim into INSTALL.txt at build time, so the
# release zip is self-documenting. Edit the wording here; it is the single
# source of truth. ``{version}`` / ``{channel}`` are filled in per build.
INSTALL_TEXT = """\
Blendkit for Maya — version {version} ({channel})
================================================================

This package bundles the Python dependencies and Blendkit client binaries.
You do NOT need to pip-install anything. Install Blender 5.0 or newer
separately for model and material conversion, and make Maya USD available.
HDRIs do not require Blender.

After unzipping you have two items:

    blendkit.mod      <- the Maya module file
    blendkit/         <- the module folder (Python + client binaries)

KEEP THESE TWO TOGETHER. Copy BOTH into one of Maya's "modules" folders:

  Windows : C:\\Users\\<you>\\Documents\\maya\\modules
  macOS   : ~/Library/Preferences/Autodesk/maya/modules
  Linux   : ~/maya/modules

  (Create the "modules" folder if it does not exist. A version-specific
   folder such as .../maya/2026/modules also works.)

So the result looks like:

  .../maya/modules/blendkit.mod
  .../maya/modules/blendkit/

Then:

  1. Start (or restart) Maya.
  2. Open Windows > Settings/Preferences > Plug-in Manager.
  3. Find "maya_plugin.py", tick "Loaded" (and "Auto load" to keep it on).
  4. A "Blendkit" menu appears in the main menu bar.

To update: replace both "blendkit.mod" and the "blendkit" folder with the
newer ones and restart Maya. The installed version is shown in the Plug-in
Manager and under Blendkit > About.

To uninstall: untick the plug-in, then delete "blendkit.mod" and the
"blendkit" folder from the modules directory.

Questions / bugs: https://github.com/BlenderKit/bk_maya/issues
"""


def write_install_text(stage_dir: str, version: str, channel: str) -> None:
    """Write ``INSTALL.txt`` (and a copy inside the module folder) at build time."""
    text = INSTALL_TEXT.format(version=version, channel=channel)
    # Top-level next to blendkit.mod — the first thing a user sees in the zip.
    with open(os.path.join(stage_dir, "INSTALL.txt"), "w", encoding="utf-8") as fh:
        fh.write(text)
    # Also inside the module folder so it travels with an installed copy.
    with open(os.path.join(stage_dir, "blendkit", "INSTALL.txt"), "w", encoding="utf-8") as fh:
        fh.write(text)
    print("Wrote INSTALL.txt")


def do_build(
    install_at=None,
    include_tests=False,
    clean_dir=None,
    client_source="build",
    client_bundle=None,
    release_tag=None,
    channel=CHANNEL_DEV,
    version=None,
    python_targets=("current",),
):
    """Build the Maya add-on into ``./out`` and a versioned zip.

    Layout produced (mirrors what the runtime expects, see
    ``bk_maya/core/client_lib.py:_addon_root``)::

        out/stage/
            blendkit.mod          # Maya module file (SIBLING of the folder)
            INSTALL.txt             # hardcoded install instructions
            blendkit/             # the module root
                bk_maya/            # python sources (incl. vendored lib/ + bk_proxor/)
                bk_maya/_build_version.py  # generated version stamp
                client/vX.Y.Z/      # platform client binaries
                README.md, LICENSE, INSTALL.txt
        out/blendkit-maya-<version>[-pyXY].zip   # ships blendkit.mod + blendkit/

    The ``.mod`` lives *next to* (not inside) the ``blendkit/`` folder because
    Maya resolves the module path on its ``+ blendkit <ver> blendkit`` line
    relative to the ``.mod`` file's own directory. Users drop BOTH items into a
    Maya ``modules`` directory.

    - install_at: list of Maya ``modules`` directories. Both ``blendkit.mod``
      and the ``blendkit/`` folder are copied into each location.
    - include_tests: also copy the repo-level ``tests/`` directory into the build.
    - clean_dir: directory to wipe after building (e.g. cached client binaries
      under the user's Blendkit data dir).
    - client_source: how to assemble ``client/``. ``"build"`` compiles the
      client locally from the submodule (unsigned, debug); ``"download"`` pulls
      the signed ``bk_client.zip`` from the bk_client GitHub releases;
      ``"local"`` unpacks a locally supplied ``bk_client.zip`` (``client_bundle``).
    - client_bundle: path to a local signed ``bk_client.zip`` (or a directory
      containing it) used when ``client_source == "local"``.
    - release_tag: optional bk_client release tag for ``client_source ==
      "download"``. When omitted, the pinned minor series (``CLIENT_VERSION`` in
      ``bk_maya/core/global_vars.py``) is resolved to its newest patch release.
    - channel: release channel (``stable`` / ``alpha`` / ``dev``) — controls the
      ``-alpha`` suffix and is recorded in the built package.
    - version: explicit full version override; otherwise computed from
      ``BASE_VERSION`` + a UTC ``YYMMDDHHmm`` stamp.
    - python_targets: one or more keys of ``PYTHON_BUILD_TARGETS``. Each target
      re-vendors ``lib/`` for its Maya interpreter and emits its own zip
      (``…-py39.zip`` / ``…-py311.zip``); ``"current"`` keeps the unsuffixed
      name. Pass ``("3.9", "3.11")`` to ship both Maya interpreter builds.
    """
    full_version = compute_version(channel, version)
    print(f"=== Building Blendkit for Maya {full_version} (channel={channel}) ===")

    out_dir = os.path.abspath("out")
    stage_dir = os.path.join(out_dir, "stage")
    addon_build_dir = os.path.join(stage_dir, "blendkit")
    shutil.rmtree(out_dir, True)
    os.makedirs(addon_build_dir)

    # Refresh vendored pure-Python dependencies inside the source tree so the
    # in-place dev install and the packaged build see the same files.
    vendor_packages(_LIB_DIR)

    # Assemble the ``client/`` folder (binaries + tools + icons). A local debug
    # ``build`` compiles from the submodule; a ``release`` pulls the signed
    # bk_client.zip (downloaded from GitHub, or a locally supplied bundle).
    client_dir = os.path.join(addon_build_dir, "client")
    if client_source == "download":
        resolved_client_version = download_client_release(client_dir, tag=release_tag)
    elif client_source == "local":
        resolved_client_version = install_local_client_bundle(client_bundle, client_dir)
    else:
        resolved_client_version = blendkit_client_build(addon_build_dir)

    # Bake the exact resolved vX.Y.Z into the bundle so the runtime locates the
    # client folder via client/RESOLVED_VERSION instead of scanning for it.
    write_resolved_client_version(client_dir, resolved_client_version)

    # Copy bk_maya/ Python sources (including vendored lib/). The bk_proxor
    # submodule is packaged separately below from its src/ layout, so exclude it
    # here. Drop dev/test artefacts from inside the tree.
    bk_ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".DS_Store",
        ".git",
        ".gitignore",
        ".vscode",
        ".ruff_cache",
        "dev.py",
        "bk_proxor",
    )
    shutil.copytree(
        "bk_maya",
        os.path.join(addon_build_dir, "bk_maya"),
        ignore=bk_ignore,
    )

    # Ship only the inner src-layout ``bk_proxor`` package as a flat
    # ``bk_maya/bk_proxor`` — the submodule's scaffolding (src/ nesting, dev
    # shim __init__, pyproject.toml, .git) is not needed at runtime.
    shutil.copytree(
        os.path.join("bk_maya", "bk_proxor", "src", "bk_proxor"),
        os.path.join(addon_build_dir, "bk_maya", "bk_proxor"),
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )

    # Stamp the exact version into the *built* package (source tree stays clean).
    write_build_version(addon_build_dir, full_version, channel)

    if include_tests:
        shutil.copytree(
            "tests",
            os.path.join(addon_build_dir, "tests"),
            ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"),
        )

    # Write the Maya module file as a SIBLING of the blendkit/ folder so the
    # module path resolves correctly once both are dropped into a Maya modules
    # directory. The module version mirrors the plugin version (minus any
    # -alpha suffix, which Maya's .mod parser does not accept) so admins can see
    # which build is registered via Maya's module manager.
    mod_path = os.path.join(stage_dir, "blendkit.mod")
    mod_version = full_version.split("-")[0]
    mod_content = (
        f"+ blendkit {mod_version} blendkit\n"
        "MAYA_PLUG_IN_PATH+:= bk_maya/plugins\n"
        "PYTHONPATH+:= .\n"
        "PYTHONPATH+:= bk_maya/lib\n"
    )
    with open(mod_path, "w", encoding="utf-8") as fh:
        fh.write(mod_content)

    # Top-level README / LICENSE are useful in the zip but not required.
    for top_level in ("README.md", "LICENSE"):
        if os.path.isfile(top_level):
            shutil.copy(top_level, os.path.join(addon_build_dir, top_level))

    # Hardcoded install instructions (top-level + inside the module folder).
    write_install_text(stage_dir, full_version, channel)

    # CREATE ZIP(S) — one per requested Python target. The client binaries and
    # sources are identical across targets; only the vendored lib/ differs, so
    # re-vendor it in place before each archive. The zip name carries the
    # version (+ a -pyXY suffix per target); contents are blendkit.mod +
    # blendkit/ at the archive root (so unzip-into-modules just works).
    stage_lib_dir = os.path.join(addon_build_dir, "bk_maya", "lib")
    built_zips = []
    for target in python_targets:
        suffix, pip_python_version = PYTHON_BUILD_TARGETS[target]
        # Swap lib/ to the versions compatible with this target's interpreter.
        shutil.rmtree(stage_lib_dir, ignore_errors=True)
        vendor_packages(stage_lib_dir, python_version=pip_python_version)

        zip_base = os.path.join(out_dir, f"blendkit-maya-{full_version}{suffix}")
        print(f"Creating ZIP archive for python target '{target}'.")
        zip_path = shutil.make_archive(zip_base, "zip", stage_dir)
        print(f"Wrote {zip_path}")
        built_zips.append(zip_path)

    if install_at is not None:
        for location in install_at:
            print(f"Installing into modules dir {location}")
            os.makedirs(location, exist_ok=True)
            # Replace the module folder.
            target_folder = os.path.join(location, "blendkit")
            shutil.rmtree(target_folder, ignore_errors=True)
            shutil.copytree(addon_build_dir, target_folder)
            # Replace the .mod file.
            shutil.copy2(mod_path, os.path.join(location, "blendkit.mod"))

    if clean_dir is not None:
        print(f"Cleaning directory {clean_dir}")
        shutil.rmtree(clean_dir, ignore_errors=True)

    print("Build done!")


### COMMAND LINE INTERFACE

parser = argparse.ArgumentParser()
parser.add_argument(
    "command",
    default="build",
    choices=["build", "release", "vendor"],
    help="""
  BUILD   = vendor lib/, build the client locally from the bk_client submodule
            (unsigned), assemble out/blendkit and zip it (used for debug).
  RELEASE = like BUILD but ships the SIGNED client: downloads bk_client.zip from
            the bk_client GitHub releases (or --client-build for a local signed
            bundle) instead of compiling.
  VENDOR  = (re)download pure-Python vendor packages into bk_maya/lib/.

  Pass --python {current,3.9,3.11,both} to build/release to control which Maya
  interpreter(s) lib/ is vendored for; 'both' emits -py39 and -py311 zips.
  """,
)
parser.add_argument(
    "--install-at",
    type=str,
    action="append",  # This allows multiple --install-at arguments
    default=None,
    help="Maya modules directory to copy the built addon into. Can be used multiple times.",
)
parser.add_argument(
    "--clean-dir",
    type=str,
    default=None,
    help="Directory to wipe after building (e.g. cached client binaries under the user's Blendkit data dir).",
)
parser.add_argument(
    "--client-build",
    type=str,
    default=os.environ.get(CLIENT_BINARIES_ENV),
    help=(
        "Path to a locally downloaded signed bk_client.zip (or a directory "
        "containing it). When set, 'release' unpacks this bundle instead of "
        f"downloading from GitHub. Defaults to ${CLIENT_BINARIES_ENV} if set."
    ),
)
parser.add_argument(
    "--client-tag",
    type=str,
    default=None,
    help=(
        "bk_client GitHub release tag to download for 'release' (e.g. 'v1.11.3'). "
        "Defaults to resolving the pinned minor series (CLIENT_VERSION in "
        "global_vars.py) to its newest published patch release."
    ),
)
parser.add_argument(
    "--channel",
    type=str,
    choices=[CHANNEL_STABLE, CHANNEL_ALPHA, CHANNEL_DEV],
    default=CHANNEL_DEV,
    help=(
        "Release channel. 'alpha' appends a -alpha suffix to the version "
        "(automated builds from 'main'); 'stable' is the regular release; "
        "'dev' is the default for local builds."
    ),
)
parser.add_argument(
    "--version",
    type=str,
    default=None,
    help=(
        "Explicit full version override (e.g. '1.0.2506071430'). When omitted "
        "the version is computed from BASE_VERSION + a UTC YYMMDDHHmm stamp."
    ),
)
parser.add_argument(
    "--python",
    type=str,
    choices=["current", "3.9", "3.11", "both"],
    default="current",
    help=(
        "Which Maya Python interpreter(s) to vendor lib/ for and emit a zip. "
        "'3.9' = Maya 2023 (requests 2.32.x), '3.11' = Maya 2024-2027 "
        "(requests 2.34.x), 'both' emits both -py39 and -py311 zips, "
        "'current' (default) keeps a single unsuffixed zip built for the "
        "running interpreter."
    ),
)
args = parser.parse_args()

# Map the --python flag to concrete PYTHON_BUILD_TARGETS keys.
py_targets = ["3.9", "3.11"] if args.python == "both" else [args.python]

if args.command == "build":
    do_build(
        args.install_at,
        clean_dir=args.clean_dir,
        client_source="build",
        channel=args.channel,
        version=args.version,
        python_targets=py_targets,
    )
elif args.command == "release":
    # Ship signed binaries: use a locally supplied signed bundle when given,
    # otherwise download the signed bk_client.zip from the GitHub releases.
    if args.client_build is not None:
        do_build(
            args.install_at,
            clean_dir=args.clean_dir,
            client_source="local",
            client_bundle=args.client_build,
            channel=args.channel,
            version=args.version,
            python_targets=py_targets,
        )
    else:
        do_build(
            args.install_at,
            clean_dir=args.clean_dir,
            client_source="download",
            release_tag=args.client_tag,
            channel=args.channel,
            version=args.version,
            python_targets=py_targets,
        )
elif args.command == "vendor":
    vendor_packages(_LIB_DIR)
else:
    parser.print_help()
