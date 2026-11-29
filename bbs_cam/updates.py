"""Finds, downloads and starts BBS-Cam updates.

  check()             ask GitHub for the latest release; compare versions
  download_verified   fetch the installer, check its SHA-256 against the
                      release's SHA256SUMS.txt, refuse anything that differs
  run_installer       start the installer in update mode (a progress bar, no
                      wizard); it waits for this app to close, upgrades in
                      place, keeps the pairing, and reopens BBS-Cam

Nothing is downloaded or run unless the user clicks "Update now". Downloads
come only from this project's release page over verified HTTPS, and the file
is locked against changes between the checksum and the launch. Nothing about
the user or the PC is sent beyond what any web request carries.

Every network call has a timeout, and check() reports any failure as "no
update": an update problem never stops the camera.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import __version__

REPO = "NBacon659/bbs-cam"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
# Fixed, not taken from the API response, so a tampered reply can't redirect the user.
DOWNLOAD_URL = f"https://github.com/{REPO}/releases/latest"
ASSET_PREFIX = f"https://github.com/{REPO}/releases/download/"
SUMS_NAME = "SHA256SUMS.txt"
# GitHub's own hosts: the API, the release page, and where release files are served from.
ALLOWED_HOSTS = frozenset({"api.github.com", "github.com", "objects.githubusercontent.com",
                           "release-assets.githubusercontent.com"})
MAX_INSTALLER_BYTES = 300 * 1024 * 1024
TEMP_PREFIX = "BBS-Cam-update-"

_VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")


class UpdateError(Exception):
    """The update could not be fetched or trusted. The message is shown to the user."""


@dataclass(frozen=True)
class Update:
    version: str
    installer_name: str = ""
    installer_url: str = ""
    sums_url: str = ""
    size: int = 0

    @property
    def installable(self) -> bool:
        """True when this release can be installed from inside the app."""
        return bool(self.installer_url and self.sums_url)


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION.match(text.strip()) if isinstance(text, str) else None
    return tuple(int(part) for part in m.groups()) if m else None


def newer_version(latest: str, current: str = __version__) -> str | None:
    """`latest` as a plain 'x.y.z' string if it is newer than `current`, else None."""
    new, cur = parse_version(latest), parse_version(current)
    if new and cur and new > cur:
        return ".".join(map(str, new))
    return None


def parse_release(release: dict, current: str = __version__) -> Update | None:
    """Turn GitHub's release JSON into an Update, or None if it isn't a newer full release."""
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    version = newer_version(release.get("tag_name", ""), current)
    if not version:
        return None
    # Only the two files we expect, by exact name, from this project's release page.
    wanted = f"BBS-Cam-Setup-{version}.exe"
    found: dict[str, dict] = {}
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") in (wanted, SUMS_NAME):
            url = asset.get("browser_download_url")
            if isinstance(url, str) and url.startswith(ASSET_PREFIX):
                found[asset["name"]] = asset
    if wanted in found and SUMS_NAME in found:
        size = found[wanted].get("size")
        return Update(version, wanted, found[wanted]["browser_download_url"],
                      found[SUMS_NAME]["browser_download_url"], size if isinstance(size, int) else 0)
    return Update(version)


def _open(url: str, timeout: float):
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise UpdateError(f"Refusing to download from {parts.hostname or 'an unknown address'}.")
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"BBS-Cam/{__version__}"})
    res = urllib.request.urlopen(req, timeout=timeout)   # verifies the TLS certificate
    final = urlparse(res.geturl())
    if final.scheme != "https" or final.hostname not in ALLOWED_HOSTS:
        res.close()
        raise UpdateError(f"Refusing a redirect to {final.hostname or 'an unknown address'}.")
    return res


def _get(url: str, limit: int, timeout: float = 10.0) -> bytes:
    with _open(url, timeout) as res:
        data = res.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("The update server sent more data than expected.")
    return data


def check(timeout: float = 6.0) -> Update | None:
    """A newer release, or None (also on any network problem)."""
    try:
        return parse_release(json.loads(_get(API_URL, 512 * 1024, timeout).decode("utf-8")))
    except (OSError, ValueError, UpdateError):
        return None


def expected_hash(sums_text: str, name: str) -> str:
    """The SHA-256 listed for `name` in a SHA256SUMS.txt. Raises if it isn't there."""
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateError(f"The release has no checksum for {name}, so it wasn't installed.")


class LockedFile:
    """A file opened so that no other program can change, replace or delete it.

    Held from before the checksum until this app exits, so what Windows is
    asked to run is exactly what was checked.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = None
        if sys.platform == "win32":
            import msvcrt

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateFileW.restype = ctypes.c_void_p
            kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                             ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            # GENERIC_READ, FILE_SHARE_READ only, OPEN_EXISTING
            handle = kernel32.CreateFileW(str(path), 0x80000000, 0x00000001, None, 3, 0x80, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise UpdateError("Could not lock the downloaded update.")
            self._file = os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb")
        else:
            self._file = open(path, "rb")

    def sha256(self) -> str:
        digest = hashlib.sha256()
        self._file.seek(0)
        for block in iter(lambda: self._file.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def download_verified(update: Update, progress=None) -> LockedFile:
    """Download the installer and check it against SHA256SUMS.txt.

    `progress(fraction)` is called as data arrives. Raises UpdateError on any
    problem; a file that doesn't match its checksum is deleted, never run.
    """
    if not update.installable:
        raise UpdateError("This release has no installer to download.")
    try:
        want = expected_hash(_get(update.sums_url, 64 * 1024).decode("utf-8", "replace"), update.installer_name)
        folder = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))
        path = folder / update.installer_name
        total = 0
        with _open(update.installer_url, 60.0) as res, open(path, "wb") as out:
            expected = update.size or int(res.headers.get("Content-Length") or 0)
            while True:
                block = res.read(256 * 1024)
                if not block:
                    break
                total += len(block)
                if total > MAX_INSTALLER_BYTES:
                    raise UpdateError("The update is larger than expected, so it wasn't installed.")
                out.write(block)
                if progress and expected:
                    progress(min(1.0, total / expected))
        locked = LockedFile(path)
        if locked.sha256() != want:
            locked.close()
            shutil.rmtree(folder, ignore_errors=True)
            raise UpdateError("The download didn't match its checksum, so it wasn't installed.")
        return locked
    except OSError as e:
        raise UpdateError(f"The update could not be downloaded ({type(e).__name__}). Check your connection.") from e


def run_installer(locked: LockedFile) -> bool:
    """Ask Windows to run the installer in update mode. False if the user said no.

    Setup needs administrator rights, so Windows shows its permission prompt.
    The caller should close the app right after a True: Setup waits for that.
    """
    shell32 = ctypes.WinDLL("shell32")
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_wchar_p, ctypes.c_int]
    result = shell32.ShellExecuteW(None, "open", str(locked.path), "/UPDATE", None, 1)
    return (result or 0) > 32


def clean_old_downloads() -> None:
    """Remove installers left behind by earlier updates."""
    try:
        for folder in Path(tempfile.gettempdir()).glob(TEMP_PREFIX + "*"):
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass
