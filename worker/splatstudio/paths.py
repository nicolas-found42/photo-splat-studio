"""Paths shared by the installed worker and its frontends."""

import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from . import PROTOCOL


def data_root() -> Path:
    override = os.environ.get("PHOTO_SPLAT_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PhotoSplatStudio"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "PhotoSplatStudio"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "PhotoSplatStudio"


def asset(name: str) -> Path:
    override = os.environ.get("PHOTO_SPLAT_ASSETS")
    if override:
        root = Path(override).expanduser().resolve()
    elif hasattr(sys, "_MEIPASS"):
        root = Path(sys._MEIPASS) / "assets"
    else:
        root = Path(__file__).resolve().parents[1] / "assets"
    relative = Path(name)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise ValueError("Asset path is outside the assets directory.")
    return (root / relative).resolve()


def register_installation(root: Path) -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    worker = Path(sys.executable).resolve()
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump({"protocol": PROTOCOL, "worker": str(worker)}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temporary, root / "installation.json")
    finally:
        temporary.unlink(missing_ok=True)
    return worker
