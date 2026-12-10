"""Worker transport and Blender import shared by the extension and desktop launcher."""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from statistics import median
import time


class BridgeError(RuntimeError):
    """An actionable worker or Blender handoff failure."""


def installation_path():
    """Locate the per-user Studio installation shared with the desktop application."""
    override = os.environ.get("PHOTO_SPLAT_HOME")
    if override:
        directory = Path(override).expanduser()
    elif sys.platform == "darwin":
        directory = Path.home() / "Library" / "Application Support" / "PhotoSplatStudio"
    elif sys.platform == "win32":
        default = Path.home() / "AppData" / "Local"
        directory = Path(os.environ.get("LOCALAPPDATA", default)) / "PhotoSplatStudio"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        directory = base / "PhotoSplatStudio"
    return directory / "installation.json"


def worker_path(value):
    if not isinstance(value, (str, Path)):
        raise BridgeError("Photo Splat Studio has no registered worker. Open the desktop app first.")
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise BridgeError("The registered worker is missing. Reinstall or reopen Photo Splat Studio.")
    return path.resolve()


def installed_worker():
    config_path = installation_path()
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BridgeError("Open the Photo Splat Studio desktop app to connect this sidebar.") from exc
    except (OSError, ValueError) as exc:
        raise BridgeError("Studio settings could not be read. Reopen the desktop app to reconnect.") from exc
    if not isinstance(config, dict) or config.get("protocol") != 1:
        raise BridgeError("The Studio worker and Blender extension need matching versions.")
    return worker_path(config.get("worker"))


def message_text(value):
    if isinstance(value, dict):
        value = value.get("message") or value.get("detail") or value.get("code")
    return str(value).strip() if value is not None else ""


def parse_response(raw, error_text, returncode, action):
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        message = error_text.decode("utf-8", errors="replace").strip()
        if returncode and message:
            raise BridgeError(message) from exc
        raise BridgeError("The Studio worker sent an unreadable response.") from exc
    if not isinstance(response, dict):
        raise BridgeError("The Studio worker sent an unexpected response.")
    if returncode or response.get("error"):
        message = message_text(response.get("error"))
        if not message:
            message = error_text.decode("utf-8", errors="replace").strip()
        raise BridgeError(message or "The Studio worker could not complete the request.")
    if action == "list":
        jobs = response.get("jobs")
        if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
            raise BridgeError("The Studio worker did not return a job history.")
    elif action == "sources":
        media = response.get("media")
        if not isinstance(media, list) or not media or not all(
            isinstance(path, str) and Path(path).is_absolute() for path in media
        ):
            raise BridgeError("The Studio worker did not return the saved input paths.")
    elif action != "info":
        job = response.get("job")
        if not isinstance(job, dict) or not isinstance(job.get("id"), str):
            raise BridgeError("The Studio worker did not return a job.")
    return response


class WorkerRequest:
    """Poll an external worker without blocking Blender's main thread."""

    def __init__(self, worker, action, payload):
        self.action = action
        self._automatic_submission = action == "submit" and "subject" not in payload
        self.started = time.monotonic()
        self.stdout = tempfile.TemporaryFile()
        self.stderr = tempfile.TemporaryFile()
        try:
            with tempfile.TemporaryFile() as stdin:
                stdin.write(json.dumps(payload).encode("utf-8"))
                stdin.seek(0)
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                self.process = subprocess.Popen(
                    [str(worker_path(worker)), action],
                    stdin=stdin,
                    stdout=self.stdout,
                    stderr=self.stderr,
                    creationflags=flags,
                )
        except (OSError, ValueError, BridgeError) as exc:
            self.close()
            if isinstance(exc, BridgeError):
                raise
            raise BridgeError(f"Studio worker could not start. {exc}") from exc

    def take_result(self):
        returncode = self.process.poll()
        if returncode is None:
            if time.monotonic() - self.started < 30:
                return None
            self.close(stop=True)
            raise BridgeError("The Studio worker did not answer. Refresh to try again.")
        try:
            self.stdout.seek(0)
            self.stderr.seek(0)
            return parse_response(
                self.stdout.read(), self.stderr.read(), returncode, self.action
            )
        except BridgeError as exc:
            # The original worker expects a photos key and an explicit subject.
            legacy_errors = {"Select at least one photo.", "Subject must be object or room."}
            if self._automatic_submission and str(exc) in legacy_errors:
                raise BridgeError("Update the Photo Splat Studio desktop app to start jobs from this extension.") from exc
            if self.action == "sources" and str(exc) == "Unknown command: sources":
                raise BridgeError("Update the Photo Splat Studio desktop app to add views to a saved job.") from exc
            raise
        finally:
            self.close()

    def close(self, *, stop=False):
        process = getattr(self, "process", None)
        if stop and process is not None and process.poll() is None:
            process.kill()
        self.stdout.close()
        self.stderr.close()


def get_job(worker, job_id):
    """Resolve a desktop-selected job before importing into a newly launched Blender."""
    executable = worker_path(worker)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        result = subprocess.run(
            [str(executable), "get"],
            input=json.dumps({"id": job_id}).encode("utf-8"),
            capture_output=True,
            timeout=30,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BridgeError(f"Blender could not read this Studio job. {exc}") from exc
    job = parse_response(result.stdout, result.stderr, result.returncode, "get")["job"]
    if job["id"] != job_id:
        raise BridgeError("The Studio worker returned a different job.")
    return job


def _output_file(job):
    if job.get("status") != "succeeded":
        raise BridgeError("This job is still waiting for a completed Gaussian splat.")
    value = job.get("output_path")
    if not isinstance(value, str) or not value:
        raise BridgeError("Studio did not report a completed splat file.")
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != ".ply" or not path.is_file():
        raise BridgeError("The completed PLY is missing. Check the job in Photo Splat Studio.")
    return path


def _recommended_camera(path):
    from mathutils import Matrix

    metadata = path.with_name("camera.json")
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            return None
        width, height = data["width"], data["height"]
        if not all(isinstance(value, int) and 1 <= value <= 32768 for value in (width, height)):
            return None
        fx, fy, cx, cy = (float(data[key]) for key in ("fx", "fy", "cx", "cy"))
        if not all(math.isfinite(value) for value in (fx, fy, cx, cy)) or min(fx, fy) <= 0:
            return None
        rows = data["world_to_camera"]
        if len(rows) not in (3, 4) or any(len(row) != 4 for row in rows):
            return None
        matrix = Matrix(rows[:3] + [[0, 0, 0, 1]])
        basis = matrix.to_3x3()
        gram = basis @ basis.transposed()
        if (
            not all(math.isfinite(value) for row in matrix for value in row)
            or abs(basis.determinant() - 1) > 0.01
            or any(abs(gram[i][j] - (i == j)) > 0.01 for i in range(3) for j in range(3))
        ):
            return None
        # PLY coordinates stay unchanged. Only convert the OpenCV camera basis to Blender.
        pose = matrix.inverted() @ Matrix.Diagonal((1, -1, -1, 1))
        return pose, width, height, fx, fy, cx, cy
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _scene_camera(context, suggested, job_id):
    import bpy

    scene = context.scene
    if scene.camera is not None and scene.camera.get("photo_splat_studio_view") == job_id:
        return scene.camera
    pose, width, height, fx, fy, cx, cy = suggested
    data = bpy.data.cameras.new("Recommended View")
    focal_ratio = fx / width
    lens = focal_ratio * data.sensor_width
    lens_limits = data.bl_rna.properties["lens"]
    supported_lens = min(max(lens, lens_limits.hard_min), lens_limits.hard_max)
    if lens != supported_lens:
        # Perspective projection depends on lens divided by sensor width.
        sensor_width = supported_lens / focal_ratio if focal_ratio > 0 else math.inf
        sensor_limits = data.bl_rna.properties["sensor_width"]
        if not sensor_limits.hard_min <= sensor_width <= sensor_limits.hard_max:
            bpy.data.cameras.remove(data)
            return None
        data.sensor_width = sensor_width
    camera = bpy.data.objects.new("Recommended View", data)
    scene.collection.objects.link(camera)
    camera.matrix_world = pose
    camera["photo_splat_studio_view"] = job_id
    data.sensor_fit = "HORIZONTAL"
    data.lens = supported_lens
    aspect = fx / fy
    data.shift_x = (width / 2 - cx) / width
    data.shift_y = (cy - height / 2) * aspect / width
    data.clip_start = 0.001
    scene.camera = camera
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = max(1.0, 1.0 / aspect)
    scene.render.pixel_aspect_y = max(1.0, aspect)
    scene.view_settings.view_transform = "Standard"
    return camera


def _frame_selection(context, obj, suggested, camera):
    import bpy
    from mathutils import Vector

    window = context.window
    if bpy.app.background or window is None or window.screen is None:
        return
    distance = None
    if suggested is not None and camera is None:
        pose = suggested[0]
        world_to_view = pose.inverted() @ obj.matrix_world
        points = obj.data.attributes["position"].data
        stride = max(1, len(points) // 2048)
        depths = [-(world_to_view @ points[i].vector).z for i in range(0, len(points), stride)]
        forward = [depth for depth in depths if math.isfinite(depth) and depth > 0.001]
        if forward:
            distance = median(forward)
    for area in window.screen.areas:
        if area.type != "VIEW_3D":
            continue
        space = area.spaces.active
        view = space.region_3d
        if view is not None and camera is not None:
            space.use_local_camera = False
            view.view_perspective = "CAMERA"
            view.view_camera_zoom = 0
            view.view_camera_offset = (0, 0)
            area.tag_redraw()
        elif view is not None and distance is not None:
            pose, width, _, fx, _, _, _ = suggested
            view.view_rotation = pose.to_quaternion()
            view.view_location = pose @ Vector((0, 0, -distance))
            view.view_distance = distance
            view.view_perspective = "PERSP"
            # The free viewport has its own aspect ratio. Keep the input camera direction.
            space.lens = min(250.0, max(1.0, fx * 36 / width))
            area.tag_redraw()
        else:
            region = next((region for region in area.regions if region.type == "WINDOW"), None)
            if region is not None:
                with context.temp_override(window=window, area=area, region=region):
                    if bpy.ops.view3d.view_selected.poll():
                        bpy.ops.view3d.view_selected(use_all_regions=False)


def import_job(context, job, *, set_render_camera=False):
    """Import exactly one native splat per worker job in the active Blender scene."""
    import bpy

    job_id = job.get("id")
    if not isinstance(job_id, str) or not job_id:
        raise BridgeError("The Studio job has no identifier.")
    path = _output_file(job)
    suggested = _recommended_camera(path)

    def select(obj):
        view_layer = context.view_layer
        if view_layer.objects.get(obj.name) is None:
            return
        for selected in context.selected_objects:
            selected.select_set(False)
        obj.select_set(True)
        view_layer.objects.active = obj
        camera = _scene_camera(context, suggested, job_id) if set_render_camera and suggested else None
        try:
            _frame_selection(context, obj, suggested, camera)
        except (RuntimeError, ValueError):
            # A viewport may disappear during workspace changes. The imported object remains usable.
            pass

    for obj in context.scene.objects:
        if obj.get("photo_splat_studio_job") == job_id:
            select(obj)
            return obj, False

    before = set(bpy.data.objects)
    try:
        result = bpy.ops.wm.ply_import(
            filepath=str(path), forward_axis="Y", up_axis="Z", import_attributes=True
        )
        added = set(bpy.data.objects) - before
        if result != {"FINISHED"} or len(added) != 1:
            raise BridgeError("Blender could not import this Gaussian splat.")
        obj = next(iter(added))
        if obj.type != "POINTCLOUD" or obj.data.type != "GAUSSIAN_SPLAT":
            raise BridgeError("The PLY did not contain a native Gaussian splat.")
    except (OSError, RuntimeError) as exc:
        for obj in set(bpy.data.objects) - before:
            bpy.data.objects.remove(obj, do_unlink=True)
        if isinstance(exc, BridgeError):
            raise
        raise BridgeError(f"Blender could not import this Gaussian splat. {exc}") from exc

    subject = {"object": "Object", "room": "Room"}.get(job.get("subject"), "Scene")
    obj.name = f"Photo Splat • {subject} {job_id[:8]}"
    obj["photo_splat_studio_job"] = job_id
    select(obj)
    return obj, True
