"""Trusted desktop entry point. Usage: blender --python open_job.py -- WORKER JOB_ID."""

import importlib.util
from pathlib import Path
import sys

import bpy


def main():
    script = Path(__file__).resolve().with_name("job_bridge.py")
    spec = importlib.util.spec_from_file_location("_photo_splat_studio_desktop_bridge", script)
    bridge = importlib.util.module_from_spec(spec)
    # The trusted bridge lives inside the signed desktop application bundle.
    write_disabled = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(bridge)
    finally:
        sys.dont_write_bytecode = write_disabled
    if bpy.app.version < (5, 3, 1):
        raise bridge.BridgeError("Open this splat in Blender 5.3.1 or newer.")
    if "--" not in sys.argv or len(sys.argv[sys.argv.index("--") + 1:]) != 2:
        raise bridge.BridgeError("Blender needs the Studio worker path and a completed job ID.")
    worker, job_id = sys.argv[sys.argv.index("--") + 1:]
    job = bridge.get_job(worker, job_id)
    fresh = not bpy.data.filepath
    if fresh and bpy.context.window and not bpy.context.scene.get("photo_splat_studio_desktop_scene"):
        scene = bpy.data.scenes.new("Photo Splat Studio")
        scene["photo_splat_studio_desktop_scene"] = True
        bpy.context.window.scene = scene
    obj, imported = bridge.import_job(bpy.context, job, set_render_camera=fresh)
    verb = "Imported" if imported else "Selected existing"
    print(f"{verb} Gaussian splat: {obj.name} ({len(obj.data.points)} points)", flush=True)


if __name__ == "__main__":
    main()
