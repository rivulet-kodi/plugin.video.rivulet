# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Downloads and installs the rivulet-engine binary from GitHub releases.

Pure Python (no Kodi imports) so this module can be exercised directly with
plain python3. lib/service_runner.py's resolve_binary() looks for the
binary at install_dir()'s pick -- ``<addon_data_dir>/bin/rivulet-engine``
(``.exe`` on Windows) everywhere except Android, where addon_data lives on
a noexec mount and install_dir() instead picks one of android_bin_dirs()'s
app-private ``/data`` locations -- install_binary() targets that exact
same install_dir() location.

Asset naming follows rivulet-kodi/rivulet-engine's .goreleaser.yml
`archives.name_template`:
    rivulet-engine_{Os-titlecased}_{arch}[v{goarm}].{tar.gz|zip}
e.g. rivulet-engine_Linux_x86_64.tar.gz, rivulet-engine_Windows_arm64.zip,
rivulet-engine_Linux_armv7.tar.gz. Download URLs and asset names are
derived deterministically from GITHUB_REPO/SERVER_TAG/asset-name -- this
module never queries the "latest release" API or a same-release
checksums.txt at runtime; see PINNED_SHA256 below for why.
"""
import errno
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile

try:
    import requests
except ImportError:  # pragma: no cover - exercised only without the dependency
    requests = None  # type: ignore[assignment]

from lib import procflags

GITHUB_REPO = "rivulet-kodi/rivulet-engine"
SERVER_TAG = "v0.37.0"
USER_AGENT = "plugin.video.rivulet"

BINARY_NAME = "rivulet-engine"
#: The optional rivulet-engine c-shared library build (cmd/librivulet-engine),
#: packaged inside the same Android release archives as
#: BINARY_NAME for c-shared library mode (see lib.libserver.LibraryServer)
#: -- the SELinux-*enforcing* Android fallback for devices where
#: verify_executable() finds exec() itself denied (see
#: UnsupportedPlatformError's docstring). Every other platform's archive
#: simply lacks this member; see _extract_library_companion()/
#: resolve_library() for why that is never an error.
LIBRARY_NAME = "librivulet-engine.so"
PART_SUFFIX = ".part"
DOWNLOAD_CHUNK_SIZE = 64 * 1024
#: (connect, read) seconds. Short on purpose: the service thread cannot
#: notice Kodi's abort while blocked in a socket call, and Kodi force-kills
#: a script that outlives its abort by ~5s. Both are per-attempt, and a
#: timed-out attempt is retried (resuming the `.part` file).
REQUEST_TIMEOUT = (4, 15)
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF = 2.0
VERIFY_TIMEOUT = 15

#: verify_executable() retries an exec that fails with ETXTBSY this many
#: times, VERIFY_ETXTBSY_DELAY seconds apart (see its docstring).
VERIFY_ETXTBSY_ATTEMPTS = 5
VERIFY_ETXTBSY_DELAY = 0.1

#: `sys.platform` values CPython reports on Apple's mobile systems, and the
#: `platform.machine()` hardware-model prefixes real iOS/tvOS devices
#: report -- see `_apple_mobile_os()` for why both are needed.
_APPLE_MOBILE_PLATFORMS = ("ios", "ipados", "tvos")
_APPLE_MOBILE_MODEL_PREFIXES = ("iphone", "ipad", "ipod", "appletv")

#: Where install_binary() records the SERVER_TAG it installed, next to the
#: binary itself so the two cannot be separated. Dot-prefixed to keep it
#: out of the way of resolve_binary()'s lookup.
TAG_STAMP_NAME = ".server-tag"
#: Where install_binary() records a SERVER_TAG whose executable it
#: downloaded but could not exec() on this device. `.server-tag` must keep
#: describing what is really installed (a working older binary may have
#: been kept), yet without a second record a device that denies exec()
#: (SELinux-enforcing Android) would never see the tag match and would
#: re-download the whole archive on every Kodi start.
ATTEMPTED_STAMP_NAME = ".server-tag-attempted"
#: Enough for any plausible tag; a bound so a corrupt/huge stamp file can
#: never be slurped whole.
TAG_STAMP_READ_LIMIT = 64
# SHA-256 digests for every rivulet-engine SERVER_TAG release asset,
# computed locally from the downloaded v0.37.0 assets on 2026-12-21 and
# cross-checked against that release's checksums.txt (they agree), then
# committed here instead of being re-fetched at runtime. Pinning matters
# because:
#  - a mutable "latest release" lookup, or trusting a same-release
#    checksums.txt asset, both trust whatever GitHub happens to be serving
#    for that tag right now -- a later force-push to the tag, a
#    re-uploaded asset, or a compromised maintainer/CI credential could
#    swap the bytes this addon downloads and executes with no
#    client-side signal at all;
#  - these digests instead only ever change via a reviewed code edit to
#    this table (together with SERVER_TAG), so upgrading the bundled
#    server is a deliberate, auditable decision, not an unattended fetch.
#
# The Android arm64/armv7 rows arrived with v0.12.1, x86_64/i386 with
# v0.19.0 (all re-verified for v0.37.0), and are what make an
# on-device server viable at all: unlike the Linux rows (pure-Go, static)
# they are cgo builds linked against bionic, verified from the published
# artifacts as `ELF pie executable ... dynamically linked` with NEEDED
# exactly {liblog.so, libdl.so, libm.so, libc.so}. Both properties are
# load-bearing -- Android ships no `/etc/resolv.conf`, so a pure-Go
# binary's resolver falls back to `127.0.0.1:53` and every tracker/DHT
# lookup fails ("nothing resolved"), while a libc++_shared.so dependency
# (what these builds NEEDed before `-static-libstdc++`) cannot be
# satisfied by a binary with no APK to bundle it in. Since v0.16.1 the same
# Android archives also carry librivulet-engine.so (c-shared, same NEEDED
# set) for library mode; the archive digest covers it. Re-check both
# whenever SERVER_TAG moves.
PINNED_SHA256 = {
    ("Android", "arm64"): "7ec5d89fbe92cbb5475e099b3b5a03f45c0958fe127728880436b684be01251f",
    ("Android", "armv7"): "7ab177fc85ad8eb4aef2be749c381169971f3dd09bd0025786cefe04fcf59656",
    ("Android", "i386"): "eb705533d7f11b03babc99b1c2854f489cbf24b6b89710fbda6caf05f38da47e",
    ("Android", "x86_64"): "86b32f7162df5d39083ab9a615748dff81a1f4c10482055fab8f7c098123b038",
    ("Darwin", "arm64"): "c82efccee5501e4d3c75cb110ae51b616794d087f82fef4904e1a65056eb36f8",
    ("Darwin", "x86_64"): "d392eab94c44538c79f6ab91592c0e8498aec47c83a2ef01bab5bc8e959bf9ea",
    ("Linux", "arm64"): "86114fa6ce252fbdb90e70e1bec171784fced88bf07a3ec3722dafcb5072b374",
    ("Linux", "armv7"): "9bf5ce4ff6fe80650b4efecd7bd225d01439f0b1944935b302573ccd535a6719",
    ("Linux", "x86_64"): "6533421d33c3a99b313dd87d39a3833167aff8a1f99f6ec11b8916eeebc5964c",
    ("Windows", "arm64"): "a6145fa838697fe03080907c8791e20455e6ae5c034ba8ada6f345fe3448598c",
    ("Windows", "x86_64"): "cb741c4f1f728694065515e25d537a10874849d7bd3581114d34da3b4ab3ca70",
}


class DownloadError(Exception):
    """Raised for any failure while fetching/installing the server binary."""


class DownloadCancelled(Exception):
    """Raised by a progress callback when the user cancels the download.
    Not a `DownloadError`: a cancel is no failure and must not be reported
    as one."""


class NoAssetError(DownloadError):
    """Raised when SERVER_TAG has no pinned asset for this platform/arch."""


class UnsupportedPlatformError(DownloadError):
    """Raised when this platform cannot run a downloaded server binary at all.

    Two families of platform qualify:

    - Android. NOT a single, outright ban -- exec() is denied by up to two
      independent mechanisms, and which one (if either) applies depends on
      the device:

      1. A mount-flag denial. Kodi's own addon_data (special://profile)
         lives on emulated external storage -- `/storage/emulated` mounted
         via FUSE, with `/storage` itself a `noexec` tmpfs above it -- so
         exec() of any file placed there fails with EACCES no matter its
         chmod mode or the device's SELinux policy; chmod(0o755) itself
         still works fine there, it just cannot buy back what the mount
         flag forbids. Confirmed empirically (Xiaomi `ross`, Android 14,
         SELinux Permissive): the exact pinned Linux/armv7 asset execs and
         serves correctly from `/data/local/tmp`, byte-for-byte identical
         to the copy that fails with "can't execute: Permission denied"
         from addon_data. This is why install_binary()'s caller now
         targets install_dir()'s app-private `/data` location
         (`/data/user/0/<pkg>/files/<addon_id>/bin`, `f2fs`, not `noexec`)
         instead of addon_data on Android -- moving off the noexec mount
         entirely sidesteps this mechanism.
      2. An SELinux-*enforcing* device's W^X policy. Kodi 19+ targets
         Android API >= 29, where Android 10+ additionally enforces W^X:
         exec() of any file under a location the app itself can write to
         -- which the private `/data` directory above still is -- is
         denied by SELinux when the device runs *enforcing* (not
         Permissive) and the running Kodi build's targetSdk is >= 29. This
         is the one case moving off addon_data does NOT fix: it is a
         cross-domain-exec policy check, not a mount property. Confirmed
         by the identical failure via the same private-directory strategy
         in elgatito/plugin.video.elementum's daemon.py (see
         `get_android_bin_folders()`/`ensure_exec_perms()`, its Popen
         call, and its `ctypes.cdll.LoadLibrary` fallback for exactly this
         case) -- issue #669 reports [Errno 13] Permission denied on an
         enforcing/SDK>=29 device even from its own app-private directory.

      So the attempt now succeeds wherever SELinux is Permissive (as on
      the device this was verified against) or the running Kodi build's
      targetSdk predates 29 (mechanism 2 does not apply), and fails only
      on an enforcing, targetSdk>=29 device -- there this exception still
      fires, from verify_executable()'s exec attempt, exactly as it did
      before this platform-specific pre-network refusal was removed.
    - iOS/iPadOS/tvOS. The sandbox forbids spawning arbitrary executables,
      and unsigned Mach-O cannot be loaded by dyld at all -- so even a
      correctly-built binary is unrunnable. Upstream publishes no
      ios/tvos asset either: the Darwin assets are macOS Mach-O
      (PLATFORM_MACOS), which those systems reject outright.

    In both cases the only remedy is pointing Settings -> Streaming server
    -> Server URL at a server running elsewhere.
    """


def platform_key():
    """Return (os_name, arch) matching the goreleaser archive naming.

    os_name is one of {"Linux", "Darwin", "Windows", "Android", "iOS",
    "tvOS"}; arch is one of {"x86_64", "i386", "arm64", "armv7", "armv6"} (or the raw
    `platform.machine()` value when it doesn't match a known mapping).
    Neither Android nor the Apple mobile systems can be recognised from
    `platform.system()` alone -- they report "Linux" and "Darwin" exactly
    as their desktop counterparts do (see `_is_android` and
    `_apple_mobile_os` for the signals that separate them).

    Android has pinned assets of its own for armv7/arm64 as of
    SERVER_TAG v0.12.1 (x86_64/i386 as of v0.19.0) (cgo builds linked against bionic -- see
    PINNED_SHA256's comment for why that matters); any other Android arch
    falls back to the matching Linux row (see select_asset()), and
    iOS/tvOS have no assets at all. The os_name value still lets callers
    report what was actually detected, and lets install_binary() refuse
    iOS/tvOS before touching the network -- Android no longer gets a
    pre-network refusal; see UnsupportedPlatformError's and
    install_binary()'s docstrings for why.
    """
    if _is_android():
        os_name = "Android"
    else:
        system = platform.system()
        os_name = _apple_mobile_os() or {
            "Linux": "Linux", "Darwin": "Darwin", "Windows": "Windows"}.get(system, system)

    machine = (platform.machine() or "").lower()
    if machine in ("x86_64", "amd64"):
        arch = "x86_64"
    elif machine in ("i386", "i686", "x86"):
        # 32-bit x86: Android-x86 boxes and old emulators running Kodi's
        # x86 APK. Only Android publishes an i386 asset.
        arch = "i386"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    elif machine == "armv6l":
        # ARMv6 (Raspberry Pi 1/Zero). The engine's 32-bit ARM builds are
        # GOARM=7 (rivulet-engine .goreleaser.yml / Makefile), so the armv7
        # asset would die with SIGILL here: report it as its own arch, which
        # install_binary() refuses before any network request instead of
        # installing a binary that crash-loops.
        arch = "armv6"
    elif machine in ("armv7l", "armv8l"):
        # armv8l: a 32-bit Android/Linux userspace running on an ARMv8
        # (aarch64) kernel reports this via platform.machine() -- the
        # normal case on Android TV sticks (e.g. Chromecast with Google
        # TV) running Kodi's armeabi-v7a APK. Treat it the same as the
        # native 32-bit ARM variants.
        arch = "armv7"
    else:
        arch = machine

    return os_name, arch


def _is_android():
    """True on Android, which reports platform.system() == "Linux" like any
    other Linux. Kodi sets ANDROID_ROOT/ANDROID_STORAGE in its process
    environment there, and some Android Python builds also report
    "android" via sys.platform."""
    if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_STORAGE"):
        return True
    return "android" in sys.platform.lower()


def _apple_mobile_os():
    """Return "tvOS"/"iOS" on an Apple mobile system, else None.

    Kodi's iOS/tvOS builds embed a CPython configured for Darwin, so
    `platform.system()` reports plain "Darwin" there exactly as it does on
    macOS -- indistinguishable without a second signal. Two are used:

    - `platform.machine()`. Unlike macOS, where it is the CPU
      architecture, on real iOS/tvOS hardware `utsname.machine` is the
      hardware model ("iPhone14,5", "AppleTV11,1"), which also tells iOS
      and tvOS apart. (Simulators report "arm64"/"x86_64" instead, and are
      not a Kodi target.)
    - `sys.platform`. CPython's own iOS support (3.13+) reports
      "ios"/"tvos" here, so a future Kodi built against it is covered
      without relying on the model string.
    """
    machine = (platform.machine() or "").lower()
    sys_platform = sys.platform.lower()
    if not (sys_platform in _APPLE_MOBILE_PLATFORMS
            or machine.startswith(_APPLE_MOBILE_MODEL_PREFIXES)):
        return None
    if sys_platform == "tvos" or machine.startswith("appletv"):
        return "tvOS"
    return "iOS"


_ANDROID_APP_DATA_RE = re.compile(r"/Android/data/([^/]+)/files/")


def android_bin_dirs(profile_dir, addon_id):
    """Return, in preference order, the Android app-private bin
    directories install_dir() could target instead of `profile_dir` --
    which on Android sits on a noexec-mounted filesystem (see
    UnsupportedPlatformError's docstring). Empty when not on Android, or
    when `profile_dir` doesn't match the Kodi-on-Android layout below.

    Kodi's Android process carries no KODI_*/HOME environment variable to
    read the app's own package name from -- confirmed empirically: only
    stock ANDROID_* vars (ANDROID_DATA, ANDROID_ROOT, ANDROID_STORAGE,
    EXTERNAL_STORAGE) are present -- so the package name is instead
    parsed out of `profile_dir` itself. Kodi's `special://profile` on
    Android always resolves under
    ".../Android/data/<package>/files/.kodi/userdata/...": extracting
    <package> from that segment gives the exact identifier Android uses
    to name the app's own private directories under `/data`.

    Two candidates are returned, most-likely-to-work first:
      - /data/user/0/<package>/files/<addon_id>/bin -- the per-user-profile
        path (Android 7+; user 0 is the only user on virtually every Kodi
        box).
      - /data/data/<package>/files/<addon_id>/bin -- the pre-multi-user
        alias, kept as a fallback for older Android releases.
    Both sit under the app's own uid-owned `/data` partition -- confirmed
    empirically as `f2fs`, not `noexec`, unlike `/storage/emulated` --
    namespaced by `addon_id` so other Kodi addons installing their own
    binaries here can never collide with this one.
    """
    if not _is_android():
        return []
    match = _ANDROID_APP_DATA_RE.search(profile_dir)
    if not match:
        return []
    package = match.group(1)
    return [
        os.path.join("/data/user/0", package, "files", addon_id, "bin"),
        os.path.join("/data/data", package, "files", addon_id, "bin"),
    ]


def install_dir(profile_dir, addon_id):
    """Return the directory install_binary() -- and every caller that must
    agree with it (service_runner.resolve_binary()/is_bundled_binary(),
    the `.server-tag` stamp) -- should target.

    On Android this is the first android_bin_dirs() candidate whose
    grandparent -- ".../<package>/files", the app's own private data
    root, which Android guarantees exists and is writable by the app the
    moment it is installed (confirmed empirically:
    /data/user/0/org.xbmc.kodi/files, mode 0770, owned by the app's own
    uid) -- already exists and is writable. That ancestor is checked
    rather than the candidate's immediate parent (".../<addon_id>")
    because that per-addon directory does not exist yet on a first
    install; install_binary()'s `os.makedirs(dest_dir, exist_ok=True)`
    creates it (and `bin` under it) in one step as long as `files` itself
    is writable, so `files` writability is the real precondition worth
    testing for.

    Falls back to the plain, historical `<profile_dir>/bin` -- correct on
    every non-Android platform, and also the exact location
    verify_executable()'s failure path deliberately leaves an unverified
    binary at when nothing was installed yet -- when not on Android, when
    `profile_dir` doesn't match the expected Android layout, or when
    neither Android candidate's `files` ancestor is usable.
    """
    for candidate in android_bin_dirs(profile_dir, addon_id):
        files_dir = os.path.dirname(os.path.dirname(candidate))
        if os.path.isdir(files_dir) and os.access(files_dir, os.W_OK):
            return candidate
    return os.path.join(profile_dir, "bin")


def resolve_library(dest_dir):
    """Return the path to the optional librivulet-engine.so companion
    install_binary() may have extracted into `dest_dir` (the exact same
    directory install_dir() picks -- see lib.libserver.LibraryServer and
    _extract_library_companion()), or None when it isn't there.

    None is the normal case, not an error: every non-Android archive
    lacks this member entirely, and so does an Android install performed
    before library-mode support existed. Callers (lib.service_runner's
    library-mode fallback) treat None as "fall back to the executable
    path" exactly like resolve_binary() finding nothing.
    """
    path = os.path.join(dest_dir, LIBRARY_NAME)
    return path if os.path.isfile(path) else None


def _asset_name(os_name, arch):
    """Return the goreleaser archive name for (os_name, arch)."""
    ext = "zip" if os_name == "Windows" else "tar.gz"
    return "rivulet-engine_%s_%s.%s" % (os_name, arch, ext)


def _asset_download_url(asset_name):
    """Deterministically derive the SERVER_TAG download URL for an asset."""
    return "https://github.com/%s/releases/download/%s/%s" % (
        GITHUB_REPO, SERVER_TAG, asset_name)


def select_asset(os_name, arch):
    """Return {"name", "url", "sha256"} for the pinned SERVER_TAG asset
    matching (os_name, arch), or None when this platform/arch combo has no
    asset at all (upstream doesn't build one, or it's otherwise
    unsupported).

    For os_name == "Android", an ("Android", arch) row is preferred and
    exists for armv7/arm64 as of v0.12.1. Any other Android arch (an
    x86_64 Android TV box, say -- upstream builds no Android asset for
    it) falls back to the ("Linux", arch) row instead: those binaries do
    exec() and serve correctly on Android once installed somewhere
    exec-capable (confirmed empirically: the pinned Linux/armv7 asset ran
    unmodified from an app-private `/data` directory), but they are
    pure-Go builds using Go's own DNS resolver, and Android ships no
    `/etc/resolv.conf` for it to read -- so every lookup falls back to
    `127.0.0.1:53` and fails ("nothing resolved") the moment the server
    needs to reach a tracker/DHT bootstrap host. Such a device needs
    either an upstream Android asset for its arch, pinned here, or a
    system resolv.conf provided some other way; there is no in-addon
    workaround for a pure-Go binary.
    """
    sha256 = PINNED_SHA256.get((os_name, arch))
    if sha256 is None and os_name == "Android":
        return select_asset("Linux", arch)
    if sha256 is None:
        return None
    name = _asset_name(os_name, arch)
    return {"name": name, "url": _asset_download_url(name), "sha256": sha256}


def _safe_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _sleep(seconds):
    time.sleep(seconds)


def _is_permanent_http_error(exc):
    """True for a 4xx a retry cannot fix (404 for a missing asset, 403 ...);
    408 and 429 are the two client errors that are about timing, not the
    request itself."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 429)


def _hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(DOWNLOAD_CHUNK_SIZE), b""):
            digest.update(block)
    return digest


def _resume_accepted(resp, offset):
    """True when the 206 `resp` has a Content-Range starting at `offset`, so
    its body continues the partial file exactly where it stopped."""
    content_range = resp.headers.get("Content-Range") or ""
    return content_range.startswith("bytes %d-" % offset)


def _download_attempt(url, dest_path, progress_cb, resume):
    """One download attempt; with `resume` it continues the existing
    `dest_path` (left by an earlier attempt or an aborted run) via an HTTP
    Range request (falling back to a full restart if
    the server ignores Range). Raises requests.RequestException on a
    transport failure, leaving the partial file in place for the retry."""
    headers = {"User-Agent": USER_AGENT}
    offset = 0
    if resume:
        try:
            offset = os.path.getsize(dest_path)
        except OSError:
            offset = 0
    if offset:
        headers["Range"] = "bytes=%d-" % offset
    resp = requests.get(url, headers=headers, stream=True, timeout=REQUEST_TIMEOUT)
    status = getattr(resp, "status_code", 200)
    if offset and (status == 416 or (status == 206 and not _resume_accepted(resp, offset))):
        # 416: the `.part` is already complete or longer than the asset.
        # A 206 for another offset cannot be appended to it either. Start
        # over from byte 0.
        resp.close()
        offset = 0
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, stream=True, timeout=REQUEST_TIMEOUT)
    try:
        resp.raise_for_status()
        if offset and getattr(resp, "status_code", 200) != 206:
            offset = 0  # server ignored Range (200): it sends the whole file
        try:
            content_length = int(resp.headers.get("Content-Length"))
        except (AttributeError, TypeError, ValueError):
            content_length = None
        total_size = content_length + offset if content_length is not None else None
        if offset:
            sha256 = _hash_file(dest_path)
            mode = "ab"
        else:
            sha256 = hashlib.sha256()
            mode = "wb"
        done = offset
        with open(dest_path, mode) as fh:
            for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                if not chunk:
                    continue
                fh.write(chunk)
                sha256.update(chunk)
                done += len(chunk)
                if progress_cb is not None:
                    progress_cb(done, total_size)
        return sha256.hexdigest()
    finally:
        resp.close()


def _download_to_file(url, dest_path, progress_cb, sleep_fn=None):
    """Stream `url` into `dest_path`, returning the sha256 hex digest.

    Retries up to DOWNLOAD_ATTEMPTS times with exponential backoff on
    transport errors, resuming the `.part` file with an HTTP Range request.
    The returned digest always covers the full file.

    A permanent 4xx (see `_is_permanent_http_error`) fails at once: a
    missing or forbidden asset will not appear within seconds, and three
    attempts would only delay the caller's own retry schedule.

    `sleep_fn(seconds)` replaces the backoff sleep; the service passes one
    that watches Kodi's abort, so a quit during a failing download does not
    wait out the backoff. It may raise to cancel the download.
    """
    if requests is None:
        raise DownloadError('the "requests" package is required to download the server binary')
    sleep = sleep_fn or _sleep
    last_exc = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        if attempt:
            sleep(DOWNLOAD_BACKOFF * (2 ** (attempt - 1)))
        try:
            return _download_attempt(url, dest_path, progress_cb, resume=True)
        except requests.RequestException as exc:
            last_exc = exc
            if _is_permanent_http_error(exc):
                break
        except Exception as exc:
            # A service abort (raised from progress_cb or sleep_fn and marked
            # `keeps_partial`) is not a corrupt state: keep the `.part` so the
            # next start resumes it with a Range request instead of
            # downloading from byte 0. A user's DownloadCancelled discards it.
            if not getattr(exc, "keeps_partial", False):
                _safe_remove(dest_path)
            raise
    _safe_remove(dest_path)
    raise DownloadError("download failed: %s" % last_exc)


def _target_member_name(os_name):
    return BINARY_NAME + (".exe" if os_name == "Windows" else "")


def _is_safe_member(name):
    """Reject archive member paths that could escape the extraction dir."""
    if not name:
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        return False
    if len(normalized) >= 2 and normalized[1] == ":":  # e.g. "C:/..."
        return False
    return not any(part == ".." for part in normalized.split("/"))


def _find_tar_member(tar, target_name):
    for info in tar.getmembers():
        if not info.isfile() or not _is_safe_member(info.name):
            continue
        if os.path.basename(info.name) == target_name:
            return info
    raise DownloadError("archive is missing the %s binary" % target_name)


def _find_zip_member(zf, target_name):
    for info in zf.infolist():
        if info.is_dir() or not _is_safe_member(info.filename):
            continue
        if os.path.basename(info.filename) == target_name:
            return info
    raise DownloadError("archive is missing the %s binary" % target_name)


def _extract_binary(archive_path, asset_name, target_name, dest_path):
    """Extract `target_name` from the downloaded archive straight to dest_path."""
    if asset_name.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as zf:
            member = _find_zip_member(zf, target_name)
            with zf.open(member) as src, open(dest_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive_path, mode="r:*") as tar:
            member = _find_tar_member(tar, target_name)
            src = tar.extractfile(member)
            if src is None:
                raise DownloadError("archive is missing the %s binary" % target_name)
            with src, open(dest_path, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _extract_library_companion(archive_path, asset_name, dest_dir):
    """Best-effort extraction of the optional librivulet-engine.so
    companion (see LIBRARY_NAME's docstring) from the archive already
    downloaded for the executable, straight into `dest_dir` -- the exact
    directory resolve_library() later looks in.

    Deliberately silent on any failure: only the Android arm64/armv7
    assets currently ship this member at all, so "not present in this
    archive" is the normal case on every other platform, not a broken
    install -- it must never fail an otherwise-good executable install
    over an optional file. That covers the final os.replace() and every
    way the archive itself can be unreadable (the same file is extracted
    again for the executable right after, which then reports the real
    error). Written via the same download-then-promote pattern as the
    executable (temp name, then os.replace()) so a partial write from an
    interrupted extraction can never leave a truncated .so where
    resolve_library() would find it.
    """
    lib_final_path = os.path.join(dest_dir, LIBRARY_NAME)
    lib_tmp_path = lib_final_path + PART_SUFFIX
    try:
        if asset_name.endswith(".zip"):
            with zipfile.ZipFile(archive_path) as zf:
                member = _find_zip_member(zf, LIBRARY_NAME)
                with zf.open(member) as src, open(lib_tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        else:
            with tarfile.open(archive_path, mode="r:*") as tar:
                member = _find_tar_member(tar, LIBRARY_NAME)
                src = tar.extractfile(member)
                if src is None:
                    return
                with src, open(lib_tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        os.replace(lib_tmp_path, lib_final_path)
    except (DownloadError, OSError, tarfile.TarError, zipfile.BadZipFile, EOFError):
        _safe_remove(lib_tmp_path)


def verify_executable(path):
    """Best-effort confirmation that the installed binary can be exec()'d.

    Runs `<path> version` and treats only an OSError raised by the exec()
    attempt itself (e.g. EACCES from a noexec-mounted addon_data, or
    ENOEXEC for a binary built for the wrong architecture) as fatal. A
    non-zero exit status or a timeout is tolerated silently: some builds
    may not implement the `version` subcommand at all, and refusing an
    otherwise-successful install over that would be a worse outcome than
    skipping the check. On Windows this spawn is window-suppressed (see
    lib/procflags.py) so a fresh install never flashes a console box.

    ETXTBSY is the exception among OSErrors: it says the file is still open
    for writing somewhere, not that the device refuses exec. A fork elsewhere
    in the process (Kodi runs many threads) can inherit the just-written
    `.part` descriptor for a few milliseconds, and recording that as a
    permanent denial would make install_binary() stamp the tag as attempted
    and never retry. So it is retried briefly and, if it still persists,
    tolerated like a timeout: the check is skipped, not failed.
    """
    for attempt in range(VERIFY_ETXTBSY_ATTEMPTS):
        try:
            subprocess.run(
                [path, "version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=VERIFY_TIMEOUT,
                **procflags.no_window_kwargs())
        except OSError as exc:
            if exc.errno != errno.ETXTBSY:
                raise UnsupportedPlatformError("%s cannot be executed on this device" % path)
            if attempt + 1 < VERIFY_ETXTBSY_ATTEMPTS:
                _sleep(VERIFY_ETXTBSY_DELAY)
        except subprocess.TimeoutExpired:
            return
        else:
            return


def install_binary(dest_dir, progress_cb=None, sleep_fn=None):
    """Download+install the rivulet-engine binary matching this platform.

    Returns the final binary path (matching lib.service_runner.resolve_binary's
    ``<addon_data_dir>/bin/rivulet-engine[.exe]`` bundled-binary lookup).
    `progress_cb(done_bytes, total_bytes)` is called for every chunk written
    during the archive download (total_bytes is None when the response
    doesn't advertise a Content-Length); it may raise (e.g. DownloadCancelled
    on user cancel) to abort the download cleanly. `sleep_fn(seconds)`
    replaces the sleep between download retries (see `_download_to_file`).

    The downloaded archive's SHA-256 is checked against PINNED_SHA256 -- a
    fixed, reviewed table for SERVER_TAG committed in this repository --
    instead of a "latest release" lookup or that release's own
    checksums.txt asset: both of those are just more data GitHub happens
    to be serving right now, no more trustworthy than the download itself.
    A mismatch is refused rather than installed, guarding against a
    compromised release (hijacked CI/CD, compromised maintainer
    credentials, or a malicious fork a user was tricked into pointing at)
    shipping a backdoored binary that would otherwise install, and later
    run, with no integrity check at all.

    The binary is chmod'd and verify_executable()'d while still under its
    `.part` name, and only promoted over any existing one once that
    passes: an install that turns out to be unrunnable must never take
    down a binary that was already serving (see the upgrade caller in
    lib.service_runner). The one exception is documented at that check.
    A successful install records SERVER_TAG via `_write_stamp` so a
    later release bump can tell this binary is out of date. An archive
    whose executable cannot be exec()'d on this device records it in
    `ATTEMPTED_STAMP_NAME` instead (see `attempted_tag`).

    The optional librivulet-engine.so companion (see LIBRARY_NAME's and
    _extract_library_companion()'s docstrings) is extracted right after
    the checksum passes, independent of whatever happens to the
    executable below -- including when verify_executable() goes on to
    raise UnsupportedPlatformError, since that is exactly the device
    lib.libserver.LibraryServer exists for. Its own archive membership is
    covered by the same PINNED_SHA256 check as the executable (they are
    the same downloaded file), so it needs no separate pin.

    Raises UnsupportedPlatformError (a DownloadError subclass) immediately,
    before any network request, on iOS/iPadOS/tvOS: sandboxing rules out
    exec()ing a downloaded binary there no matter where it is installed, so
    there is nothing to gain by fetching one (see that exception's
    docstring). Android has no such pre-network refusal: `dest_dir` is
    normally install_dir()'s app-private location, which usually allows
    exec() (see UnsupportedPlatformError's docstring for the two mechanisms
    that can still deny it there), so the download always proceeds and
    verify_executable() decides afterward -- on failure it re-raises this
    same exception post-network, with the archive already downloaded and
    the chmod'd binary deliberately left in place (see the
    verify_executable() call below). Also raises NoAssetError (a
    DownloadError subclass), before any network request, when this
    platform/arch has no pinned SERVER_TAG asset -- for Android only
    reachable on an arch with neither an Android nor a Linux row (see
    select_asset()). Raises DownloadError on any other failure.
    """
    apple_mobile = _apple_mobile_os()
    if apple_mobile:
        raise UnsupportedPlatformError(
            "%s sandboxing blocks executing downloaded binaries; point "
            "Settings -> Streaming server -> Server URL at a server "
            "running elsewhere instead" % apple_mobile)

    os_name, arch = platform_key()
    if arch == "armv6":
        raise UnsupportedPlatformError(
            "the server binary needs an ARMv7 CPU; this device reports ARMv6. "
            "Point Settings -> Streaming server -> Server URL at a server "
            "running elsewhere instead")
    asset = select_asset(os_name, arch)
    if asset is None:
        raise NoAssetError("no pinned %s release asset for %s/%s" % (SERVER_TAG, os_name, arch))

    asset_name = asset["name"]
    download_url = asset["url"]
    expected_sha256 = asset["sha256"]

    os.makedirs(dest_dir, exist_ok=True)
    # Named after the pinned digest: a `.part` left by another SERVER_TAG or
    # asset must never be resumed into this one (its bytes would be spliced
    # into a download that then fails the checksum).
    archive_name = ".stremio-server-%s%s" % (expected_sha256[:12].lower(), PART_SUFFIX)
    archive_path = os.path.join(dest_dir, archive_name)
    _remove_stale_archives(dest_dir, archive_name)

    keep_archive = False
    try:
        try:
            digest = _download_to_file(download_url, archive_path, progress_cb, sleep_fn)
        except Exception as exc:
            keep_archive = getattr(exc, "keeps_partial", False)
            raise

        if digest.lower() != expected_sha256.lower():
            raise DownloadError("checksum mismatch for %s" % asset_name)

        _extract_library_companion(archive_path, asset_name, dest_dir)

        target_name = _target_member_name(os_name)
        final_path = os.path.join(dest_dir, target_name)
        tmp_binary_path = final_path + PART_SUFFIX
        try:
            _extract_binary(archive_path, asset_name, target_name, tmp_binary_path)
            if os_name != "Windows":
                os.chmod(tmp_binary_path, 0o755)
            # Verify BEFORE promoting: this function is now also the
            # upgrade path (see lib.service_runner's
            # _upgrade_bundled_if_stale), so a replacement that cannot be
            # exec'd must not be allowed to clobber a binary that was
            # serving fine -- the caller's "keep the installed one"
            # fallback would otherwise be handed a path pointing at the
            # broken new file.
            try:
                verify_executable(tmp_binary_path)
            except UnsupportedPlatformError:
                # Nothing installed yet, so there is nothing to protect,
                # and leaving the (chmod'd, correctly-hashed) binary in
                # place is what lets the service's unsupported_platform
                # latch self-heal if the cause was a transient
                # noexec/EACCES condition rather than a permanent ban --
                # resolve_binary() finding it later clears the latch.
                # `.server-tag` stays untouched (it must keep describing
                # what is really installed), but the failed attempt is
                # recorded: exec() is denied by the device, not by this
                # tag, so re-downloading the archive on every start would
                # only repeat the same outcome.
                if not os.path.exists(final_path):
                    os.replace(tmp_binary_path, final_path)
                _write_stamp(dest_dir, ATTEMPTED_STAMP_NAME)
                raise
            os.replace(tmp_binary_path, final_path)
        finally:
            _safe_remove(tmp_binary_path)
    finally:
        if not keep_archive:
            _safe_remove(archive_path)

    _write_stamp(dest_dir, TAG_STAMP_NAME)
    return final_path


def _remove_stale_archives(dest_dir, keep_name):
    """Delete download leftovers of other assets (and the pre-digest
    `.stremio-server.part` name)."""
    try:
        names = os.listdir(dest_dir)
    except OSError:
        return
    for name in names:
        if name != keep_name and name.startswith(".stremio-server") and name.endswith(PART_SUFFIX):
            _safe_remove(os.path.join(dest_dir, name))


def _read_stamp(dest_dir, name):
    try:
        with open(os.path.join(dest_dir, name)) as fh:
            return fh.read(TAG_STAMP_READ_LIMIT).strip() or None
    except (OSError, UnicodeError):
        return None


def installed_tag(dest_dir):
    """Return the SERVER_TAG the binary currently in `dest_dir` was
    installed from, or None when unknown.

    None covers every case callers must treat identically -- "not the
    current tag": no stamp file (installed before stamping existed, the
    write failed, or only an unrunnable build was fetched, see
    `attempted_tag`), an unreadable one, one that is not decodable text,
    and an empty one.
    """
    return _read_stamp(dest_dir, TAG_STAMP_NAME)


def attempted_tag(dest_dir):
    """Return the SERVER_TAG whose archive was last downloaded but whose
    executable this device refused to exec(), or None.

    A caller deciding whether `dest_dir` needs a (re)download must treat a
    tag equal to SERVER_TAG here like a match in `installed_tag()`:
    fetching the same archive again cannot change the device's answer.
    """
    return _read_stamp(dest_dir, ATTEMPTED_STAMP_NAME)


def _write_stamp(dest_dir, name):
    """Record SERVER_TAG as `name` next to the binary in `dest_dir`.

    Best-effort on purpose: the binary is already installed by the time
    this runs, so failing the whole install over a stamp write would turn
    a working server into a user-visible error. A missing stamp only costs
    the reader reporting None, which callers treat as "not the current
    tag" -- i.e. one redundant reinstall attempt, not a broken install.
    """
    try:
        with open(os.path.join(dest_dir, name), "w") as fh:
            fh.write(SERVER_TAG)
    except OSError:
        pass
