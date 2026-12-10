"""Build the offline, native Photo Splat Studio worker and its pinned assets."""

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "worker"
RUNTIME = ROOT / "desktop" / "runtime"
DEFAULT_CACHE = Path.home() / ".cache" / "photo-splat-studio" / "runtime-assets"
BRUSH_RELEASE = "https://github.com/ArthurBrussee/brush/releases/download/v0.3.0"
DEPTH_RELEASE = "https://github.com/nicolas-found42/photo-splat-studio/releases/download/runtime-assets-v1"


@dataclass(frozen=True)
class Download:
    name: str
    url: str
    sha256: str


@dataclass(frozen=True)
class Brush:
    archive: Download
    executable: str
    executable_sha256: str


def brush(archive: str, archive_sha256: str, executable_sha256: str) -> Brush:
    executable = "brush_app.exe" if archive.endswith(".zip") else "brush_app"
    return Brush(
        Download(archive, f"{BRUSH_RELEASE}/{archive}", archive_sha256),
        executable,
        executable_sha256,
    )


DEPTH = Download(
    "depth-dynamic.onnx",
    f"{DEPTH_RELEASE}/depth-dynamic.onnx",
    "ca8c0e3f9f543bad6238cab8ec3581b127ffb2afe517413cb4f0673334426fe4",
)

BRUSH = {
    "macos-arm64": brush(
        "brush-app-aarch64-apple-darwin.tar.xz",
        "65b2631398c839be3c1d4d7160fe2326389dec87830aac0710985e6690a1048c",
        "8380ed40cce870025393e1ea0257e0752351c67a409d827b76dc75ec3a999a71",
    ),
    "windows-x64": brush(
        "brush-app-x86_64-pc-windows-msvc.zip",
        "b68e3e9cf052d51bf3ee30776fa5a364de7f2ba13b58443128ff797bb7bcfcd6",
        "37e46cbf808b9983dd15a5f9a25328dbe43e7e06d53c4f59fbeaeb10e3a5b34a",
    ),
    "linux-x64": brush(
        "brush-app-x86_64-unknown-linux-gnu.tar.xz",
        "4f0f9a8785d1951c62df26aae247c02c5bba32b00f40b06df4e1c9b867399e20",
        "13d28ee06a388bc4e987774e890b594d60a75bba26064e82b4ee338a78f158a4",
    ),
}

TARGETS = {
    ("Darwin", "arm64"): "macos-arm64",
    ("Windows", "amd64"): "windows-x64",
    ("Windows", "x86_64"): "windows-x64",
    ("Linux", "x86_64"): "linux-x64",
}

NOTICE_PACKAGES = (
    "av",
    "flatbuffers",
    "numpy",
    "onnxruntime",
    "packaging",
    "Pillow",
    "protobuf",
    "pycolmap",
    "PyInstaller",
    "setuptools",
)


def verify(path: Path, expected: str) -> None:
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual != expected:
        raise RuntimeError(f"SHA-256 mismatch for {path}. Expected {expected}, got {actual}.")


def cached_asset(download: Download, cache: Path) -> Path:
    destination = cache / download.name
    if destination.exists():
        verify(destination, download.sha256)
        return destination
    request = Request(download.url, headers={"User-Agent": "photo-splat-studio-worker-build"})
    temporary = tempfile.NamedTemporaryFile(dir=cache, prefix=f".{download.name}-", delete=False)
    partial = Path(temporary.name)
    try:
        with temporary, urlopen(request, timeout=90) as response:
            if not response.url.startswith("https://"):
                raise RuntimeError(f"Insecure redirect for {download.name}.")
            shutil.copyfileobj(response, temporary)
        verify(partial, download.sha256)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def unpack_brush(archive: Path, entry: Brush, destination: Path) -> None:
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as source:
            matches = [
                member for member in source.infolist()
                if not member.is_dir() and PurePosixPath(member.filename).name == entry.executable
            ]
            if len(matches) != 1:
                raise RuntimeError(f"Expected one {entry.executable} in {archive.name}.")
            with source.open(matches[0]) as member, destination.open("wb") as output:
                shutil.copyfileobj(member, output)
    else:
        with tarfile.open(archive, "r:xz") as source:
            matches = [
                member for member in source.getmembers()
                if member.isfile() and PurePosixPath(member.name).name == entry.executable
            ]
            if len(matches) != 1:
                raise RuntimeError(f"Expected one {entry.executable} in {archive.name}.")
            with source.extractfile(matches[0]) as member, destination.open("wb") as output:
                shutil.copyfileobj(member, output)
    verify(destination, entry.executable_sha256)
    destination.chmod(0o755)


def ensure_build_environment(target: str) -> None:
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13):
        raise RuntimeError("Worker builds require native CPython 3.13.")
    lock = WORKER / f"requirements-build-{target}.lock"
    requirements = re.findall(r"(?m)^([\w.-]+)==([^\s\\]+)", lock.read_text(encoding="utf-8"))
    for name, expected in requirements:
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            actual = "not installed"
        if actual != expected:
            raise RuntimeError(
                f"{name} must be {expected} to build this worker (found {actual}). "
                f"Install the pinned build requirements from {lock.relative_to(ROOT)}."
            )


def stage_licenses(destination: Path) -> None:
    shutil.copytree(ROOT / "licenses", destination)
    python_prefix = Path(sys.base_prefix)
    candidates = (
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        python_prefix / "LICENSE.txt",
        python_prefix / "LICENSE",
    )
    python_license = next((path for path in candidates if path.is_file()), None)
    if python_license is None:
        raise RuntimeError(f"CPython license not found under {python_prefix}.")
    shutil.copyfile(python_license, destination / "CPython-LICENSE.txt")
    for package in NOTICE_PACKAGES:
        wheel = importlib.metadata.distribution(package)
        for item in wheel.files or ():
            if ".." in item.parts or not any(word in item.name.lower() for word in ("license", "notice", "copying", "authors")):
                continue
            if item.suffix.lower() not in {"", ".apache", ".bsd", ".md", ".rst", ".txt"}:
                continue
            source = wheel.locate_file(item)
            if source.is_file():
                output = destination / package / item
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, output)


def replace_runtime(staged: Path, staging_root: Path) -> None:
    previous = staging_root / "previous-runtime"
    if RUNTIME.exists():
        RUNTIME.rename(previous)
    try:
        staged.rename(RUNTIME)
    except OSError:
        if previous.exists():
            previous.rename(RUNTIME)
        raise


def build(cache: Path) -> Path:
    machine = (platform.system(), platform.machine().lower())
    if machine not in TARGETS:
        raise RuntimeError(f"Unsupported native worker build target: {machine[0]} {machine[1]}.")
    target = TARGETS[machine]
    ensure_build_environment(target)
    cache.mkdir(parents=True, exist_ok=True)
    engine = BRUSH[target]
    depth_file = cached_asset(DEPTH, cache)
    brush_archive = cached_asset(engine.archive, cache)
    windows = target == "windows-x64"
    brush_name = "brush.exe" if windows else "brush"
    executable = "photo-splat-worker.exe" if windows else "photo-splat-worker"

    RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".worker-build-", dir=RUNTIME.parent) as temporary:
        stage = Path(temporary)
        assets = stage / "assets"
        assets.mkdir()
        shutil.copyfile(depth_file, assets / DEPTH.name)
        stock_brush = stage / brush_name
        unpack_brush(brush_archive, engine, stock_brush)
        stage_licenses(stage / "licenses")
        env = dict(os.environ, PHOTO_SPLAT_WORKER_STAGE=str(stage))
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--noconfirm",
                "--distpath", str(stage / "dist"), "--workpath", str(stage / "work"),
                str(WORKER / "photo-splat-worker.spec"),
            ],
            cwd=ROOT, env=env, check=True,
        )
        built = stage / "dist" / "photo-splat-worker"
        internal = built / "_internal"
        video_lock_file = ROOT / "licenses" / "pyav-upstream" / "source-lock.json"
        video_lock = json.loads(video_lock_file.read_text(encoding="utf-8"))
        expected_video_libraries = video_lock["wheels"][target]["vendored_files"]
        missing = [name for name in expected_video_libraries if not (internal / name).is_file()]
        if missing:
            raise RuntimeError(f"PyInstaller did not bundle the expected PyAV libraries: {', '.join(missing)}.")
        bundled_assets = internal / "assets"
        verify(bundled_assets / DEPTH.name, DEPTH.sha256)
        # PyInstaller may reclassify and re-sign executables even if marked as data.
        # Stage the stock engine after collection to retain its exact upstream bytes.
        bundled_brush = bundled_assets / brush_name
        shutil.copyfile(stock_brush, bundled_brush)
        verify(bundled_brush, engine.executable_sha256)
        bundled_brush.chmod(0o755)
        if not (built / executable).is_file():
            raise RuntimeError("PyInstaller output is missing the worker executable.")
        replace_runtime(built, stage)
    return RUNTIME / executable


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--assets-cache",
        type=Path,
        default=DEFAULT_CACHE,
        help=f"Directory for verified upstream archives and model weights (default: {DEFAULT_CACHE}).",
    )
    args = parser.parse_args()
    try:
        executable = build(args.assets_cache.expanduser().resolve())
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Worker build failed: {error}\n")
    print(f"Built worker: {executable}")


if __name__ == "__main__":
    main()
