"""Photo Splat Studio's native Blender sidebar."""

import json
import math
from pathlib import Path
import textwrap
import time
from uuid import uuid4

import bpy
from bpy.props import (
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)

from .job_bridge import BridgeError, WorkerRequest, import_job, installed_worker, message_text


_STATUSES = {
    "queued": ("Queued", "TIME"),
    "running": ("Running", "PLAY"),
    "succeeded": ("Ready", "CHECKMARK"),
    "failed": ("Failed", "ERROR"),
    "cancelled": ("Cancelled", "CANCEL"),
}
_PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")
_PHOTO_GLOB = ";".join(f"*{extension}" for item in _PHOTO_TYPES for extension in (item, item.upper()))
_request = None
_submission = None
_refresh_at = 0.0


class PHOTOSPLATSTUDIO_PG_photo(bpy.types.PropertyGroup):
    path: StringProperty(subtype="FILE_PATH")


class PHOTOSPLATSTUDIO_PG_job(bpy.types.PropertyGroup):
    job_id: StringProperty()
    status: StringProperty()
    stage: StringProperty()
    progress: FloatProperty(min=0, max=1)
    input_count: IntProperty(min=0)
    output_path: StringProperty(subtype="FILE_PATH")
    thumbnail_path: StringProperty(subtype="FILE_PATH")
    error_text: StringProperty()
    warnings_json: StringProperty(default="[]")
    subject: StringProperty()
    quality: StringProperty()


class PHOTOSPLATSTUDIO_PG_state(bpy.types.PropertyGroup):
    photos: CollectionProperty(type=PHOTOSPLATSTUDIO_PG_photo)
    jobs: CollectionProperty(type=PHOTOSPLATSTUDIO_PG_job)
    job_index: IntProperty(min=0)
    subject: EnumProperty(
        name="Subject",
        items=(
            ("object", "Object", "A single object photographed from many angles"),
            ("room", "Room", "An indoor space photographed from many positions"),
        ),
    )
    quality: EnumProperty(
        name="Quality",
        items=(
            ("standard", "Standard", "Use the faster reconstruction settings"),
            ("high", "High", "Spend more time reconstructing fine detail"),
        ),
    )
    connection: StringProperty(default="Connecting to Photo Splat Studio…")
    error_text: StringProperty()
    notice: StringProperty()


def _state(context):
    return getattr(context.window_manager, "photo_splat_studio", None)


def _selected(state):
    return state.jobs[state.job_index] if state.job_index < len(state.jobs) else None


def _write_job(row, job):
    row.job_id = job["id"]
    for key in ("status", "stage", "output_path", "thumbnail_path", "subject", "quality"):
        value = job.get(key)
        setattr(row, key, value if isinstance(value, str) else "")
    count = job.get("input_count")
    row.input_count = count if isinstance(count, int) and 0 <= count <= 2_147_483_647 else 0
    progress = job.get("progress")
    row.progress = progress if isinstance(progress, (float, int)) and math.isfinite(progress) else 0
    row.error_text = message_text(job.get("error"))
    warnings = job.get("warnings")
    row.warnings_json = json.dumps([message_text(item) for item in warnings if item]) if isinstance(warnings, list) else "[]"


def _replace_jobs(state, jobs):
    current = _selected(state)
    previous_id = current.job_id if current else None
    state.jobs.clear()
    state.job_index = 0
    for job in jobs:
        if not isinstance(job.get("id"), str) or not job["id"]:
            continue
        row = state.jobs.add()
        _write_job(row, job)
        if row.job_id == previous_id:
            state.job_index = len(state.jobs) - 1


def _store_job(state, job):
    index = next((i for i, row in enumerate(state.jobs) if row.job_id == job["id"]), None)
    if index is None:
        _write_job(state.jobs.add(), job)
        state.jobs.move(len(state.jobs) - 1, 0)
        state.job_index = 0
    else:
        _write_job(state.jobs[index], job)
        state.job_index = index


def _redraw():
    wm = bpy.context.window_manager
    if wm is None:
        return
    for window in wm.windows:
        if window.screen is not None:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()


def _start(state, action, payload, *, clear_error=True):
    global _request, _refresh_at
    if _request is not None and _request.action != "list":
        state.error_text = "A Studio request is still finishing."
        return False
    if _request is not None:
        _request.close(stop=True)
        _request = None
    if clear_error:
        state.error_text = ""
    try:
        _request = WorkerRequest(installed_worker(), action, payload)
    except BridgeError as exc:
        state.connection = str(exc)
        _refresh_at = time.monotonic() + 8
        return False
    state.connection = ""
    return True


def _tick():
    global _request, _refresh_at, _submission
    state = _state(bpy.context)
    if state is None:
        return 0.5
    if _request is not None:
        action = _request.action
        try:
            result = _request.take_result()
            if result is None:
                return 0.25
        except (BridgeError, OSError) as exc:
            _request.close(stop=True)
            _request = None
            state.error_text = str(exc)
            _refresh_at = time.monotonic() + 8
        else:
            _request = None
            if action == "list":
                _replace_jobs(state, result["jobs"])
            else:
                _store_job(state, result["job"])
                if action == "submit":
                    _submission = None
                    state.notice = "Photos sent to Studio."
                elif action == "cancel":
                    state.notice = "Cancellation requested."
                elif action == "retry":
                    state.notice = "Job queued for another attempt."
            _refresh_at = time.monotonic() + (2 if any(j.status in {"queued", "running"} for j in state.jobs) else 8)
        _redraw()
    elif time.monotonic() >= _refresh_at:
        if not _start(state, "list", {}, clear_error=False):
            _redraw()
    return 0.25 if _request is not None else 0.75


class PHOTOSPLATSTUDIO_OT_choose_photos(bpy.types.Operator):
    bl_idname = "photo_splat_studio.choose_photos"
    bl_label = "Select Photos"
    bl_description = "Select JPEG, PNG, WebP, TIFF, or BMP photos for this reconstruction"

    directory: StringProperty(subtype="DIR_PATH")
    filepath: StringProperty(subtype="FILE_PATH")
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    filter_glob: StringProperty(default=_PHOTO_GLOB, options={"HIDDEN"})

    def invoke(self, context, _event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        selections = [Path(self.directory) / item.name for item in self.files]
        if not selections and self.filepath:
            selections = [Path(self.filepath)]
        try:
            paths = list(dict.fromkeys(path.resolve(strict=True) for path in selections))
            if not paths or any(not p.is_file() or p.suffix.lower() not in _PHOTO_TYPES for p in paths):
                raise ValueError("Select one or more JPEG, PNG, WebP, TIFF, or BMP files.")
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        state = _state(context)
        state.photos.clear()
        for path in paths:
            state.photos.add().path = str(path)
        state.error_text = ""
        state.notice = ""
        return {"FINISHED"}


class PHOTOSPLATSTUDIO_OT_submit(bpy.types.Operator):
    bl_idname = "photo_splat_studio.submit"
    bl_label = "Reconstruct"
    bl_description = "Send these photos to the shared Studio job queue"

    @classmethod
    def poll(cls, context):
        state = _state(context)
        return bool(state and len(state.photos))

    def execute(self, context):
        global _submission
        state = _state(context)
        photos = tuple(photo.path for photo in state.photos)
        key = photos, state.subject, state.quality
        if _submission is None or _submission[0] != key:
            _submission = key, str(uuid4())
        payload = dict(photos=photos, subject=state.subject, quality=state.quality, request_id=_submission[1])
        return {"FINISHED"} if _start(state, "submit", payload) else {"CANCELLED"}


class PHOTOSPLATSTUDIO_OT_refresh(bpy.types.Operator):
    bl_idname = "photo_splat_studio.refresh"
    bl_label = "Refresh Studio Jobs"
    bl_description = "Refresh job history and reconnect to Photo Splat Studio"

    def execute(self, context):
        return {"FINISHED"} if _start(_state(context), "list", {}) else {"CANCELLED"}


class PHOTOSPLATSTUDIO_OT_job_action(bpy.types.Operator):
    bl_idname = "photo_splat_studio.job_action"
    bl_label = "Change Studio Job"

    action: EnumProperty(items=(("cancel", "Cancel", ""), ("retry", "Retry", "")))

    def execute(self, context):
        state = _state(context)
        job = _selected(state)
        if job is None:
            return {"CANCELLED"}
        valid = {"queued", "running"} if self.action == "cancel" else {"failed", "cancelled"}
        if job.status not in valid:
            return {"CANCELLED"}
        return {"FINISHED"} if _start(state, self.action, {"id": job.job_id}) else {"CANCELLED"}


class PHOTOSPLATSTUDIO_OT_import_job(bpy.types.Operator):
    bl_idname = "photo_splat_studio.import_job"
    bl_label = "Import Gaussian Splat"
    bl_description = "Import the completed job into the current scene"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        state = _state(context)
        job = _selected(state) if state else None
        return bool(job and job.status == "succeeded" and context.mode == "OBJECT")

    def execute(self, context):
        state = _state(context)
        row = _selected(state)
        job = dict(id=row.job_id, status=row.status, output_path=row.output_path, subject=row.subject)
        try:
            obj, added = import_job(context, job)
        except BridgeError as exc:
            state.error_text = str(exc)
            return {"CANCELLED"}
        state.error_text = ""
        state.notice = f"Imported {obj.name}." if added else "This splat is already in the current scene."
        return {"FINISHED"}


def _job_name(job):
    subject = {"object": "Object", "room": "Room"}.get(job.subject, "Splat")
    return f"{subject} {job.job_id[:8]}"


class PHOTOSPLATSTUDIO_UL_jobs(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active_data, _active_propname, _index=0):
        label, icon = _STATUSES.get(item.status, ("Updating", "DOT"))
        row = layout.row(align=True)
        row.label(text=_job_name(item), icon=icon)
        row.label(text=label)


def _lines(layout, message, icon="NONE"):
    for i, line in enumerate(textwrap.wrap(message, width=40)):
        layout.label(text=line, icon=icon if i == 0 else "NONE")


class VIEW3D_PT_photo_splat_studio(bpy.types.Panel):
    bl_label = "Photo Splat Studio"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Splat Studio"

    def draw(self, context):
        layout = self.layout
        state = _state(context)
        busy = _request is not None and _request.action != "list"
        form = layout.column(align=True)
        form.operator("photo_splat_studio.choose_photos", icon="FILE_FOLDER")
        if state.photos:
            form.label(text=f"{len(state.photos)} photos selected")
        form.prop(state, "subject")
        form.prop(state, "quality")
        submit = form.row()
        submit.enabled = not busy and not state.connection
        submit.operator("photo_splat_studio.submit", icon="PLAY")

        layout.separator()
        header = layout.row(align=True)
        header.label(text="Studio Jobs")
        refresh = header.row(align=True)
        refresh.enabled = not busy
        refresh.operator("photo_splat_studio.refresh", text="", icon="FILE_REFRESH")
        if len(state.jobs):
            layout.template_list("PHOTOSPLATSTUDIO_UL_jobs", "", state, "jobs", state, "job_index", rows=4)
        elif not state.connection:
            layout.label(text="No reconstruction jobs yet.")

        job = _selected(state)
        if job is not None:
            if job.input_count:
                layout.label(text=f"{job.input_count} photos • {job.quality.title() or 'Standard'}")
            if job.status in {"queued", "running"}:
                stage = job.stage.replace("_", " ").replace("-", " ").strip().capitalize()
                stage = stage or _STATUSES[job.status][0]
                layout.progress(factor=job.progress, type="BAR", text=f"{stage} · {job.progress:.0%}")
                row = layout.row()
                row.enabled = not busy
                row.operator("photo_splat_studio.job_action", text="Cancel Job", icon="CANCEL").action = "cancel"
            elif job.status in {"failed", "cancelled"}:
                row = layout.row()
                row.enabled = not busy
                row.operator("photo_splat_studio.job_action", text="Retry Job", icon="FILE_REFRESH").action = "retry"
            elif job.status == "succeeded":
                layout.operator("photo_splat_studio.import_job", icon="IMPORT")
            _lines(layout, job.error_text, "ERROR")
            for warning in json.loads(job.warnings_json):
                _lines(layout, warning, "INFO")

        if busy:
            layout.label(text="Updating Studio…", icon="TIME")
        _lines(layout, state.connection, "INFO")
        _lines(layout, state.error_text, "ERROR")
        if not state.error_text:
            _lines(layout, state.notice)


_CLASSES = (
    PHOTOSPLATSTUDIO_PG_photo,
    PHOTOSPLATSTUDIO_PG_job,
    PHOTOSPLATSTUDIO_PG_state,
    PHOTOSPLATSTUDIO_OT_choose_photos,
    PHOTOSPLATSTUDIO_OT_submit,
    PHOTOSPLATSTUDIO_OT_refresh,
    PHOTOSPLATSTUDIO_OT_job_action,
    PHOTOSPLATSTUDIO_OT_import_job,
    PHOTOSPLATSTUDIO_UL_jobs,
    VIEW3D_PT_photo_splat_studio,
)


def register():
    global _refresh_at
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.photo_splat_studio = PointerProperty(type=PHOTOSPLATSTUDIO_PG_state)
    _refresh_at = 0.0
    bpy.app.timers.register(_tick, first_interval=0.1, persistent=True)


def unregister():
    global _request, _submission
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if _request is not None:
        _request.close(stop=True)
        _request = None
    _submission = None
    del bpy.types.WindowManager.photo_splat_studio
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
