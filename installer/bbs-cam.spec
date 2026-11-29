# PyInstaller recipe for BBS-Cam.exe (run through build.ps1).
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                 VarFileInfo, VarStruct, VSVersionInfo)

root = Path(SPECPATH).parent
version = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', (root / "bbs_cam" / "__init__.py").read_text()).group(1)
numbers = tuple(int(n) for n in version.split(".")) + (0,)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "BaconBitsStudio"),
            StringStruct("FileDescription", "BBS-Cam"),
            StringStruct("FileVersion", version),
            StringStruct("InternalName", "BBS-Cam"),
            StringStruct("LegalCopyright", "BaconBitsStudio. Licensed under the GNU GPL v2."),
            StringStruct("OriginalFilename", "BBS-Cam.exe"),
            StringStruct("ProductName", "BBS-Cam"),
            StringStruct("ProductVersion", version),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

datas = [
    (str(root / "bbs_cam" / "static"), "bbs_cam/static"),
    (str(root / "bbs_cam" / "assets" / "logo.png"), "bbs_cam/assets"),
    (str(root / "bbs_cam" / "assets" / "logo.ico"), "bbs_cam/assets"),
]
datas += collect_data_files("customtkinter")

a = Analysis(
    [str(root / "installer" / "launch.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=collect_submodules("aiortc") + collect_submodules("pyvirtualcam"),
    excludes=["pytest", "IPython", "matplotlib", "PyQt5", "PyQt6", "PySide6", "setuptools", "pip"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="BBS-Cam",
    console=False,
    upx=False,
    icon=str(root / "bbs_cam" / "assets" / "logo.ico"),
    version=version_info,
)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="BBS-Cam")
