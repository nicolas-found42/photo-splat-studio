"""Native Windows Brush compatibility probe with process-local software Vulkan."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess

import pycolmap

from build_worker import BRUSH, Download, cached_asset, unpack_brush
from ci_multiview import FIXTURE_BOWL, pose, prepare, render


MESA = Download(
    "mesa3d-26.3.1-release-msvc.7z",
    "https://github.com/pal1000/mesa-dist-win/releases/download/26.3.1/mesa3d-26.3.1-release-msvc.7z",
    "64e84cf13d67dd354640bf443ed0445e6a83afd06a5729f0750b3744d633b3f1",
)


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def amd64(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            return False
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        return stream.read(6) == b"PE\0\0\x64\x86"


def chromium_vulkan():
    ideas = (
        Path("Google/Chrome/Application"),
        Path("Microsoft/Edge/Application"),
    )
    for program_files in (os.environ["ProgramFiles"], os.environ.get("ProgramFiles(x86)")):
        if not program_files:
            continue
        for name in ideas:
            root = Path(program_files) / name
            for found in sorted(root.glob("*/vulkan-1.dll"), reverse=True):
                if amd64(found):
                    return found.parent
    return None


def try_driver(key, brush, scene, output, manifest, driver, timeout):
    result = {"manifest": manifest.name, "driver_sha256": sha(driver)}
    env = {"VK_DRIVER_FILES": str(manifest), "VK_ICD_FILENAMES": str(manifest)}
    try:
        extra = render(brush, scene, output / key, env, timeout=timeout)
        result.update(extra)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        result.update(status="failed", reason=str(error))
    if result["status"] == "passed":
        adapter = result.get("adapter") or ""
        if "device_type: Cpu" not in adapter or "backend: Vulkan" not in adapter:
            result.update(status="failed", reason=f"Unexpected renderer: {adapter}")
    print(f"{key}: {result}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proof", required=True, type=Path)
    args = parser.parse_args()
    output = args.proof.resolve()
    output.mkdir()
    external = output / "external"
    external.mkdir()
    receipt = output / "receipt.json"
    results = {"fixture": FIXTURE_BOWL.base, "pycolmap": pycolmap.__version__, "renderer": {}}

    def record():
        receipt.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    scene, images, models = prepare(output, FIXTURE_BOWL)
    results["pose"] = pose(images, models, output / "pose.db", FIXTURE_BOWL)
    record()
    print(f"Verified native Windows pose: {results['pose']}", flush=True)
    posed = output / "undistorted"
    pycolmap.undistort_images(
        posed, models / "0", images,
        undistort_options=pycolmap.UndistortCameraOptions(max_image_size=640),
        jpeg_quality=96, num_threads=4,
    )

    chrome = chromium_vulkan()
    loader = chrome / "vulkan-1.dll" if chrome else Path(os.environ["SystemRoot"]) / "System32/vulkan-1.dll"
    if not loader.is_file() or not amd64(loader):
        raise RuntimeError("No x64 Vulkan loader found in runner browsers or Windows System32")
    results["loader"] = {"origin": str(loader), "sha256": sha(loader)}
    shutil.copy2(loader, external / loader.name)

    entry = BRUSH["windows-x64"]
    brush = external / entry.executable
    unpack_brush(cached_asset(entry.archive, external), entry, brush)
    if not amd64(brush):
        raise RuntimeError("Official Brush executable is not Windows AMD64")
    results["brush_sha256"] = sha(brush)
    if chrome:
        manifest = chrome / "vk_swiftshader_icd.json"
        driver = chrome / "vk_swiftshader.dll"
        if manifest.is_file() and driver.is_file() and amd64(driver):
            results["renderer"]["swiftshader"] = try_driver(
                "swiftshader", brush, posed, output, manifest, driver, 75,
            )
            record()
            if results["renderer"]["swiftshader"]["status"] == "passed":
                return
    else:
        results["renderer"]["swiftshader"] = {"status": "unavailable"}

    seven_zip = shutil.which("7z") or str(Path(os.environ["ProgramFiles"]) / "7-Zip/7z.exe")
    container = cached_asset(MESA, external)
    mesa = external / "mesa"
    subprocess.run(
        [seven_zip, "x", "-y", f"-o{mesa}", str(container),
         "x64/lvp_icd.x86_64.json", "x64/vulkan_lvp.dll"],
        check=True, timeout=60,
    )
    results["renderer"]["lavapipe"] = try_driver(
        "lavapipe", brush, posed, output,
        mesa / "x64/lvp_icd.x86_64.json", mesa / "x64/vulkan_lvp.dll", 180,
    )
    record()
    if results["renderer"]["lavapipe"]["status"] != "passed":
        raise RuntimeError("Neither software Vulkan driver completed the native Windows probe")


if __name__ == "__main__":
    main()
