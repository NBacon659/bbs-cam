"""Where BBS-Cam keeps its files."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
STATIC = PACKAGE / "static"
ASSETS = PACKAGE / "assets"


def data_dir() -> Path:
    """Per-user folder for the pairing token, TLS key, settings and log.

    It lives under %LOCALAPPDATA%, which only the signed-in Windows user (and
    administrators) can read, and never inside the install folder.
    """
    override = os.environ.get("BBS_CAM_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    target = Path(base) / "BBS-Cam" if base else Path.home() / ".bbs-cam"
    # Source checkouts used to keep this next to the code; carry it over once
    # so an existing Home Screen bookmark keeps working.
    legacy = PACKAGE.parent / ".bbs-cam"
    if not getattr(sys, "frozen", False) and not target.exists() and legacy.is_dir():
        try:
            shutil.copytree(legacy, target)
        except OSError:
            pass
    return target
