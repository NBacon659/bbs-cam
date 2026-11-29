"""Write THIRD-PARTY-NOTICES.txt: every package in this environment that ships in the app.

    python tools/make_notices.py <output file>
"""
from __future__ import annotations

import importlib.metadata as md
import sys
from pathlib import Path

# Build tools that are not part of the installed program.
NOT_SHIPPED = {"pip", "setuptools", "wheel", "pyinstaller", "pyinstaller-hooks-contrib", "altgraph",
               "pefile", "pywin32-ctypes"}
LICENSE_NAMES = ("license", "licence", "copying", "notice", "authors")

EXTRA = """\
FFmpeg and codec libraries (bundled inside PyAV)
    The PyAV package includes FFmpeg (libavcodec, libavformat, libavutil,
    libswscale, libswresample, libavfilter, libavdevice) together with
    libvpx, libopus, dav1d, SVT-AV1, libwebp, x264, x265 and others. This
    FFmpeg build includes GPL components (x264, x265) and is therefore
    licensed under the GNU General Public License, version 2 or later.
    Source: https://ffmpeg.org and https://github.com/PyAV-Org/pyav-ffmpeg

Python
    The Python runtime and standard library, Python Software Foundation
    License Version 2. https://www.python.org

Tcl/Tk
    Tcl/Tk license (BSD style). https://www.tcl.tk
"""


def main() -> None:
    out = Path(sys.argv[1])
    parts = ["BBS-Cam: third-party software notices", "=" * 76, "",
             "BBS-Cam itself is licensed under the GNU General Public License, version 2",
             "(see COPYING.txt). It includes the components below, each under its own license.",
             "", EXTRA]
    dists = sorted(md.distributions(), key=lambda d: (d.metadata["Name"] or "").lower())
    for dist in dists:
        name = dist.metadata["Name"]
        if not name or name.lower() in NOT_SHIPPED:
            continue
        meta = dist.metadata
        license_ = meta.get("License-Expression") or (meta.get("License") or "").strip().splitlines()[0:1] or ""
        if isinstance(license_, list):
            license_ = license_[0] if license_ else ""
        if not license_:
            license_ = "; ".join(c.split("::")[-1].strip() for c in meta.get_all("Classifier") or []
                                 if c.startswith("License"))
        parts += ["-" * 76, f"{name} {dist.version}", f"License: {license_ or 'see below'}"]
        if meta.get("Home-page"):
            parts.append(f"Home page: {meta['Home-page']}")
        parts.append("")
        for file in dist.files or []:
            if ".dist-info" in str(file) and file.suffix != ".py" and \
                    any(file.name.lower().startswith(n) for n in LICENSE_NAMES):
                try:
                    parts += [Path(file.locate()).read_text(encoding="utf-8", errors="replace").strip(), ""]
                except OSError:
                    pass
    out.write_text("\r\n".join("\n".join(parts).splitlines()) + "\r\n", encoding="utf-8")
    print("Wrote", out)


if __name__ == "__main__":
    main()
