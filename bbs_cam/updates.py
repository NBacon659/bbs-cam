"""Tells the user when a newer BBS-Cam has been published.

One HTTPS request to GitHub's public releases API. Nothing about the user or
the PC is sent beyond what any web request carries. BBS-Cam never downloads or
runs an update by itself: it only points the user at the releases page.
"""
from __future__ import annotations

import json
import re
import urllib.request

from . import __version__

REPO = "NBacon659/bbs-cam"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
# Fixed, not taken from the API response, so a tampered reply can't redirect the user.
DOWNLOAD_URL = f"https://github.com/{REPO}/releases/latest"

_VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION.match(text.strip()) if isinstance(text, str) else None
    return tuple(int(part) for part in m.groups()) if m else None


def newer_version(latest: str, current: str = __version__) -> str | None:
    """`latest` as a plain 'x.y.z' string if it is newer than `current`, else None."""
    new, cur = parse_version(latest), parse_version(current)
    if new and cur and new > cur:
        return ".".join(map(str, new))
    return None


def check(timeout: float = 6.0) -> str | None:
    """Version string of a newer release, or None (also on any network problem)."""
    req = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"BBS-Cam/{__version__}",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # verifies the TLS certificate
            data = json.loads(res.read(512 * 1024).decode("utf-8"))
        if data.get("draft") or data.get("prerelease"):
            return None
        return newer_version(data.get("tag_name", ""))
    except (OSError, ValueError, AttributeError):
        return None
