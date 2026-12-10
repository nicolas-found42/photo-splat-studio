"""Verify the installed Blender extension and its actual packaged-worker import."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import bpy


def verify_additive_draft(worker, sidebar, bridge, job):
    state = bpy.context.window_manager.photo_splat_studio
    addition = Path(job["thumbnail_path"]).resolve()
    result = bpy.ops.photo_splat_studio.choose_photos(
        "EXEC_DEFAULT", filepath=str(addition),
        source_job_id=job["id"], source_quality=job["quality"],
    )
    if result != {"FINISHED"}:
        raise RuntimeError("Blender could not request the saved job inputs")
    deadline = time.monotonic() + 10
    while sidebar._request is not None and time.monotonic() < deadline:
        sidebar._tick()
        time.sleep(0.02)
    if sidebar._request is not None or state.error_text:
        raise RuntimeError(f"Blender did not load the saved job inputs: {state.error_text}")
    draft = [Path(entry.path).resolve() for entry in state.media]
    if (
        len(draft) != job["input_count"] + 1
        or len(set(draft)) != len(draft)
        or draft[-1] != addition
        or state.quality != job["quality"]
    ):
        raise RuntimeError("Blender did not prepare an additive draft with the saved quality")
    if bridge.get_job(worker, job["id"]) != job:
        raise RuntimeError("Preparing an additive draft changed the original job")
    print("Validated Blender saved inputs and additive draft without changing the original job.")


def verify_desktop_handoff(worker, job, vertices):
    resources = worker.parent.parent
    app = resources.parent.parent
    launcher = resources / "blender_extension" / "open_job.py"
    if app.suffix != ".app" or not launcher.is_file():
        raise RuntimeError(f"Cannot find the installed macOS Blender launcher at {launcher}")
    environment = dict(os.environ)
    environment.pop("PYTHONDONTWRITEBYTECODE", None)
    for invocation in range(1, 3):
        command = [
            bpy.app.binary_path, "--factory-startup", "--offline-mode", "--background",
            "--python-exit-code", "1", "--python", str(launcher), "--", str(worker), job["id"],
        ]
        result = subprocess.run(
            command, env=environment, capture_output=True, text=True,
            encoding="utf-8", timeout=60,
        )
        print(result.stdout, end="")
        if result.returncode or f"({vertices} points)" not in result.stdout:
            raise RuntimeError(f"Packaged Blender launcher failed: {result.stderr}")
        subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", str(app)],
            check=True, timeout=60,
        )
        print(f"Packaged Blender launch {invocation} preserved the strict macOS app seal.")


def main():
    directory = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
    receipt = json.loads((directory / "installed-smoke.json").read_text(encoding="utf-8"))
    os.environ["PHOTO_SPLAT_HOME"] = receipt["info"]["data_root"]
    addon = "bl_ext.user_default.photo_splat_studio"
    if addon not in bpy.context.preferences.addons:
        raise RuntimeError(f"The packaged Blender extension did not enable: {addon}")
    sidebar = importlib.import_module(addon)
    bridge = importlib.import_module(f"{addon}.job_bridge")

    worker = bridge.installed_worker()
    if not worker.samefile(receipt["info"]["worker"]):
        raise RuntimeError("Blender did not discover the worker from the installed package")
    job = bridge.get_job(worker, receipt["job"]["id"])
    verify_additive_draft(worker, sidebar, bridge, job)
    obj, imported = bridge.import_job(bpy.context, job)
    if not imported or obj.type != "POINTCLOUD" or obj.data.type != "GAUSSIAN_SPLAT":
        raise RuntimeError("Blender did not create a native Gaussian splat")
    if len(obj.data.points) != receipt["ply"]["vertices"]:
        raise RuntimeError("Blender imported a different vertex count")
    same, imported_again = bridge.import_job(bpy.context, job)
    if imported_again or same != obj:
        raise RuntimeError("Importing the same job duplicated the Gaussian splat")
    vertices = len(obj.data.points)
    print(f"Validated installed Blender extension with {vertices} native splats.")
    verify_desktop_handoff(worker, job, vertices)


if __name__ == "__main__":
    main()
