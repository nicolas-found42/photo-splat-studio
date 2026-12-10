"""Verify the installed Blender extension and its actual packaged-worker import."""
import importlib
import json
import os
from pathlib import Path
import sys

import bpy


def main():
    directory = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
    receipt = json.loads((directory / "installed-smoke.json").read_text(encoding="utf-8"))
    os.environ["PHOTO_SPLAT_HOME"] = receipt["info"]["data_root"]
    addon = "bl_ext.user_default.photo_splat_studio"
    if addon not in bpy.context.preferences.addons:
        raise RuntimeError(f"The packaged Blender extension did not enable: {addon}")
    bridge = importlib.import_module(f"{addon}.job_bridge")

    worker = bridge.installed_worker()
    if not worker.samefile(receipt["info"]["worker"]):
        raise RuntimeError("Blender did not discover the worker from the installed package")
    job = bridge.get_job(worker, receipt["job"]["id"])
    obj, imported = bridge.import_job(bpy.context, job)
    if not imported or obj.type != "POINTCLOUD" or obj.data.type != "GAUSSIAN_SPLAT":
        raise RuntimeError("Blender did not create a native Gaussian splat")
    if len(obj.data.points) != receipt["ply"]["vertices"]:
        raise RuntimeError("Blender imported a different vertex count")
    same, imported_again = bridge.import_job(bpy.context, job)
    if imported_again or same != obj:
        raise RuntimeError("Importing the same job duplicated the Gaussian splat")
    print(f"Validated installed Blender extension with {len(obj.data.points)} native splats.")


if __name__ == "__main__":
    main()
