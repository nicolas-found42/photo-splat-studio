# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from importlib.metadata import distribution
from pathlib import Path

worker = Path(SPECPATH)
stage = Path(os.environ["PHOTO_SPLAT_WORKER_STAGE"])

# Preserve wheel-relative libraries for delocate (macOS) and auditwheel (Linux).
# PyInstaller's av hook already includes Windows delvewheel sidecars as data.
wheel_binaries = []
wheel_data = []
native_packages = ("pycolmap",) if sys.platform == "win32" else ("pycolmap", "av")
for package in native_packages:
    wheel = distribution(package)
    for file in wheel.files or ():
        if file.parts[0] != f"{package}.libs" and file.parts[:2] != (package, ".dylibs"):
            continue
        entry = (str(wheel.locate_file(file)), str(file.parent))
        if file.suffix.lower() in {".dll", ".dylib", ".so"} or ".so." in file.name:
            wheel_binaries.append(entry)
        else:
            wheel_data.append(entry)

analysis = Analysis(
    [str(worker / "launch.py")],
    pathex=[str(worker)],
    binaries=wheel_binaries,
    datas=[
        (str(stage / "assets"), "assets"),
        (str(stage / "licenses"), "licenses"),
        *wheel_data,
    ],
    hiddenimports=["av", "numpy", "onnxruntime", "PIL.Image", "pycolmap"],
    excludes=["readline"],
    noarchive=False,
)
if sys.platform == "linux":
    # libmvec belongs to the host glibc, like libm and libc.
    analysis.binaries = [entry for entry in analysis.binaries if entry[0] != "libmvec.so.1"]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="photo-splat-worker",
    console=True,
    strip=False,
    upx=False,
)
bundle = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="photo-splat-worker",
)
