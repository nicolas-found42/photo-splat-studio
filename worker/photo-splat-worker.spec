# -*- mode: python ; coding: utf-8 -*-

import os
from importlib.metadata import distribution
from pathlib import Path

worker = Path(SPECPATH)
stage = Path(os.environ["PHOTO_SPLAT_WORKER_STAGE"])

# PyCOLMAP loads these native wheel dependencies relative to its extension.
# Include the wheel layout for both macOS delocate and Windows/Linux sidecars.
colmap_binaries = []
colmap_data = []
wheel = distribution("pycolmap")
for file in wheel.files:
    if file.parts[0] != "pycolmap.libs" and file.parts[:2] != ("pycolmap", ".dylibs"):
        continue
    entry = (str(wheel.locate_file(file)), str(file.parent))
    if file.suffix.lower() in {".dll", ".dylib", ".so"} or ".so." in file.name:
        colmap_binaries.append(entry)
    else:
        colmap_data.append(entry)

analysis = Analysis(
    [str(worker / "launch.py")],
    pathex=[str(worker)],
    binaries=colmap_binaries,
    datas=[
        (str(stage / "assets"), "assets"),
        (str(stage / "licenses"), "licenses"),
        *colmap_data,
    ],
    hiddenimports=["numpy", "onnxruntime", "PIL.Image", "pycolmap"],
    excludes=["readline"],
    noarchive=False,
)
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
