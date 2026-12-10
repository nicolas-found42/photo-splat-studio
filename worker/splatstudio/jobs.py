"""Persistent reconstruction jobs and supervision of one attempt at a time per job."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import traceback
from uuid import UUID, uuid4

from .video import VIDEO_SUFFIXES, is_video

PHOTO_SUFFIXES = frozenset((".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"))
MEDIA_SUFFIXES = PHOTO_SUFFIXES | VIDEO_SUFFIXES

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    attempt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    output_path TEXT,
    thumbnail_path TEXT,
    error TEXT,
    warnings TEXT NOT NULL DEFAULT '[]',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    engine_pid INTEGER,
    dispatch_at REAL NOT NULL DEFAULT 0
)
"""


def identifier(value) -> str:
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("Expected a job or request UUID.") from error


@contextmanager
def lock_file(path: Path):
    """Return whether the attempt's advisory lock was acquired without waiting."""
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def payload_for(arguments: dict) -> dict:
    media = arguments.get("media", arguments.get("photos"))
    if "media" in arguments and "photos" in arguments and media != arguments["photos"]:
        raise ValueError("Supply one media selection per request.")
    if not isinstance(media, list) or not media:
        raise ValueError("Select at least one photo or video.")
    for filename in media:
        if not isinstance(filename, str) or not Path(filename).is_absolute():
            raise ValueError("Each photo or video must have an absolute path.")
    subject = arguments.get("subject", "auto")
    if subject not in ("auto", "object", "room"):
        raise ValueError("Subject must be auto, object, or room.")
    quality = arguments.get("quality")
    if quality not in ("standard", "high"):
        raise ValueError("Quality must be standard or high.")
    return {"media": media, "subject": subject, "quality": quality}


def read_payload(serialized: str) -> dict:
    """Read both the original photos-only payload and the current media payload."""
    payload = json.loads(serialized)
    if "media" not in payload:
        payload["media"] = payload.pop("photos")
    return payload


def available_media(media: list[str]) -> None:
    for filename in media:
        path = Path(filename)
        if not path.is_file():
            kind = "Video" if is_video(path) else "Photo"
            raise ValueError(f"{kind} is missing or unavailable: {filename}")


def video_sampling(path: Path, root: Path) -> dict:
    # The engine publishes this atomic, attempt-local receipt before registration.
    # It remains available if the attempt is cancelled or fails after sampling.
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            return {}
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(result, dict):
        return {}
    frame_count = result.get("frame_count")
    videos = result.get("videos")
    if type(frame_count) is int and frame_count >= 0 and isinstance(videos, list):
        return {"frame_count": frame_count, "videos": videos}
    return {}


def public_job(row: sqlite3.Row, root: Path) -> dict:
    payload = read_payload(row["payload"])
    media = payload["media"]
    video_count = sum(is_video(Path(filename)) for filename in media)
    photo_count = len(media) - video_count
    if video_count:
        mode = "mixed" if photo_count else "video"
    else:
        mode = "single_photo" if photo_count == 1 else "multi_photo"
    job = {key: row[key] for key in (
        "id", "status", "stage", "progress", "output_path", "thumbnail_path", "error", "created_at"
    )}
    if row["cancel_requested"] and row["status"] == "running":
        job["stage"] = "cancelling"
    job.update(input_count=len(media), photo_count=photo_count, video_count=video_count,
               input_mode=mode, subject=payload["subject"], quality=payload["quality"],
               warnings=json.loads(row["warnings"]))
    if video_count:
        directory = root / "jobs" / row["id"] / row["attempt"]
        job.update(video_sampling(directory / "video-sampling.json", root))
    return job


def worker_command(action: str, job_id: str, attempt: str) -> list[str]:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        # Run the installed package, or the checkout directly without relying on the caller's cwd.
        command.extend(["-m", "splatstudio"])
    return [*command, action, job_id, attempt]


def spawn(root: Path, directory: Path, action: str, job_id: str, attempt: str) -> subprocess.Popen:
    env = os.environ.copy()
    env["PHOTO_SPLAT_HOME"] = str(root)
    if not getattr(sys, "frozen", False):
        code = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (code, env.get("PYTHONPATH"))))
    else:
        # New independent PyInstaller instances can outlive the process that launches them.
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    kwargs = {"start_new_session": True}
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        if action == "_supervise":
            flags |= subprocess.DETACHED_PROCESS
        kwargs = {"creationflags": flags}
    with (directory / "worker.log").open("ab", buffering=0) as log:
        return subprocess.Popen(
            worker_command(action, job_id, attempt), cwd=directory, env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kwargs,
        )


class Jobs:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connection() as database:
            database.execute(SCHEMA)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.root / "jobs.sqlite3", timeout=5)) as database:
            database.row_factory = sqlite3.Row
            database.execute("PRAGMA synchronous=EXTRA")
            with database:
                yield database

    def directory(self, job_id: str, attempt: str) -> Path:
        directory = self.root / "jobs" / identifier(job_id) / identifier(attempt)
        if not directory.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("Attempt directory is outside local storage.")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def row(self, job_id: str) -> sqlite3.Row:
        with self.connection() as database:
            row = database.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("Job not found.")
        return row

    def submit(self, arguments: dict) -> dict:
        job_id = identifier(arguments.get("request_id"))
        payload = payload_for(arguments)
        paths = payload["media"]
        # A repeat can recover its original status even if the media have since moved.
        with self.connection() as database:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute("SELECT payload FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                if "media" in arguments:
                    for filename in paths:
                        path = Path(filename)
                        if path.suffix.lower() not in MEDIA_SUFFIXES:
                            raise ValueError(f"Unsupported photo or video format: {path.name}")
                available_media(paths)
                if not any(is_video(Path(filename)) for filename in paths):
                    # Keep the legacy on-disk key for still-only selections.
                    payload["photos"] = payload.pop("media")
                database.execute(
                    "INSERT INTO jobs (id, payload, attempt, created_at) VALUES (?, ?, ?, ?)",
                    (job_id, json.dumps(payload, sort_keys=True), str(uuid4()),
                     datetime.now(timezone.utc).isoformat()),
                )
            elif read_payload(row["payload"]) != payload:
                raise ValueError("This request ID belongs to a different media selection or settings.")
        return self.get(job_id)

    def sources(self, raw_id: str) -> list[str]:
        return read_payload(self.row(identifier(raw_id))["payload"])["media"]

    def get(self, raw_id: str) -> dict:
        job_id = identifier(raw_id)
        row = self.row(job_id)
        if row["status"] == "queued":
            self.dispatch(row)
        elif row["status"] == "running":
            self.recover(row)
        elif row["status"] == "succeeded" and not all(
            row[key] and Path(row[key]).is_file() for key in ("output_path", "thumbnail_path")
        ):
            with self.connection() as database:
                database.execute(
                    """UPDATE jobs SET status = 'failed', stage = 'failed',
                           output_path = NULL, thumbnail_path = NULL, error = ?
                       WHERE id = ? AND attempt = ? AND status = 'succeeded'""",
                    ("Saved files are missing. Retry to rebuild the result.", job_id, row["attempt"]),
                )
        return public_job(self.row(job_id), self.root)

    def list(self) -> list[dict]:
        with self.connection() as database:
            ids = [row["id"] for row in database.execute(
                "SELECT id FROM jobs ORDER BY created_at DESC, id DESC"
            )]
        return [self.get(job_id) for job_id in ids]

    def dispatch(self, row: sqlite3.Row) -> None:
        attempt, job_id = row["attempt"], row["id"]
        now = time.time()
        if 0 <= now - row["dispatch_at"] < 3:
            return
        with self.connection() as database:
            acquired = database.execute(
                """UPDATE jobs SET dispatch_at = ?
                   WHERE id = ? AND attempt = ? AND status = 'queued' AND dispatch_at = ?""",
                (now, job_id, attempt, row["dispatch_at"]),
            ).rowcount
        if acquired:
            try:
                spawn(self.root, self.directory(job_id, attempt), "_supervise", job_id, attempt)
            except (OSError, ValueError) as error:
                with self.connection() as database:
                    database.execute(
                        """UPDATE jobs SET status = 'failed', stage = 'failed', error = ?
                           WHERE id = ? AND attempt = ? AND status = 'queued' AND dispatch_at = ?""",
                        (f"Could not launch reconstruction: {error}", job_id, attempt, now),
                    )

    def recover(self, row: sqlite3.Row) -> None:
        directory = self.directory(row["id"], row["attempt"])
        with lock_file(directory / "supervisor.lock") as abandoned, lock_file(directory / "engine.lock") as stopped:
            if not (abandoned and stopped):
                return
            # The process group may survive the process that held the advisory lock.
            if os.name != "nt" and group_exists(row["engine_pid"]):
                return
            cleanup_staging(directory)
            if row["cancel_requested"]:
                self.finish(row["id"], row["attempt"], "cancelled")
            else:
                self.finish(row["id"], row["attempt"], "failed",
                            error="Reconstruction was interrupted. Retry to start a new attempt.")

    def cancel(self, raw_id: str) -> dict:
        job_id = identifier(raw_id)
        self.row(job_id)
        with self.connection() as database:
            database.execute(
                """UPDATE jobs SET cancel_requested = 1,
                       status = CASE status WHEN 'queued' THEN 'cancelled' ELSE status END,
                       stage = CASE status WHEN 'queued' THEN 'cancelled' ELSE stage END
                   WHERE id = ? AND status IN ('queued', 'running')""", (job_id,),
            )
        return self.get(job_id)

    def retry(self, raw_id: str) -> dict:
        job_id = identifier(raw_id)
        row = self.row(job_id)
        if row["status"] in ("failed", "cancelled"):
            available_media(read_payload(row["payload"])["media"])
            with self.connection() as database:
                database.execute(
                    """UPDATE jobs SET attempt = ?, status = 'queued', stage = 'queued',
                           progress = 0, cancel_requested = 0, engine_pid = NULL, dispatch_at = 0,
                           output_path = NULL, thumbnail_path = NULL, error = NULL, warnings = '[]'
                       WHERE id = ? AND attempt = ? AND status IN ('failed', 'cancelled')""",
                    (str(uuid4()), job_id, row["attempt"]),
                )
        return self.get(job_id)

    def finish(self, job_id: str, attempt: str, status: str, *, error=None, warnings=(),
               output=None, thumbnail=None) -> None:
        with self.connection() as database:
            database.execute(
                """UPDATE jobs SET
                       status = CASE WHEN cancel_requested THEN 'cancelled' ELSE ? END,
                       stage = CASE WHEN cancel_requested THEN 'cancelled' ELSE ? END,
                       progress = CASE WHEN cancel_requested = 0 AND ? = 'succeeded' THEN 1 ELSE progress END,
                       error = CASE WHEN cancel_requested THEN NULL ELSE ? END,
                       warnings = CASE WHEN cancel_requested THEN '[]' ELSE ? END,
                       output_path = CASE WHEN cancel_requested THEN NULL ELSE ? END,
                       thumbnail_path = CASE WHEN cancel_requested THEN NULL ELSE ? END
                   WHERE id = ? AND attempt = ? AND status IN ('queued', 'running')""",
                (status, status, status, error, json.dumps(list(warnings)), output, thumbnail, job_id, attempt),
            )


def group_exists(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def windows_job(attempt: str, *, owner: bool):
    """The supervisor holds the kill handle and the engine joins before running tools."""
    if os.name != "nt":
        yield None
        return
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def function(name, arguments, result=wintypes.BOOL):
        api = getattr(kernel, name)
        api.argtypes = arguments
        api.restype = result
        return api

    create = function("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE)
    open_job = function("OpenJobObjectW", [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE)
    close = function("CloseHandle", [wintypes.HANDLE])
    name = f"Local\\PhotoSplatStudio-{attempt}"
    handle = create(None, name) if owner else open_job(0x0001, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if owner:
            set_information = function("SetInformationJobObject", [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ])
            limits = ExtendedLimits()
            limits.basic.flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not set_information(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            terminate = function("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT])

            def stop():
                if not terminate(handle, 1):
                    raise ctypes.WinError(ctypes.get_last_error())

            yield stop
        else:
            assign = function("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE])
            current = function("GetCurrentProcess", [], wintypes.HANDLE)
            if not assign(handle, current()):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close(handle)
    if not owner:
        # The supervisor must be the only open handle while the engine works.
        yield None


def stop_engine(process: subprocess.Popen, stop_windows) -> None:
    if stop_windows:
        stop_windows()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        return
    for sig, timeout in ((signal.SIGTERM, 2), (signal.SIGKILL, 3)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            process.poll()
            if not group_exists(process.pid):
                break
            time.sleep(0.05)
        if not group_exists(process.pid):
            break
    process.wait(timeout=3)
    if group_exists(process.pid):
        raise RuntimeError("Waiting for reconstruction subprocesses to stop.")


def cleanup_staging(directory: Path) -> None:
    """Remove engine-owned multiview scratch after its processes have stopped."""
    for folder in directory.glob(".multiview-*"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        # Windows can take a short time to close native process handles.
        for attempt in range(3):
            try:
                shutil.rmtree(folder)
                break
            except FileNotFoundError:
                break
            except OSError as error:
                if attempt == 2:
                    print(f"Could not clear reconstruction staging: {error}", file=sys.stderr, flush=True)
                else:
                    time.sleep(0.10)


def attempt_output(directory: Path, name: str, magic: bytes) -> str:
    file = directory / name
    if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"Reconstruction did not produce {name}.")
    with file.open("r+b") as stream:
        if stream.read(len(magic)) != magic or os.fstat(stream.fileno()).st_size <= len(magic):
            raise ValueError(f"Reconstruction produced an invalid {name}.")
        if name == "scene.ply" and stream.readline(3) not in (b"\n", b"\r\n"):
            raise ValueError("Reconstruction produced an invalid PLY header.")
        if name == "thumbnail.jpg":
            stream.seek(-2, os.SEEK_END)
            if stream.read() != b"\xff\xd9":
                raise ValueError("Reconstruction produced an incomplete JPEG thumbnail.")
        os.fsync(stream.fileno())
    return str(file.resolve())


def supervise(jobs: Jobs, job_id: str, attempt: str) -> int:
    directory = jobs.directory(job_id, attempt)
    with lock_file(directory / "supervisor.lock") as owns:
        if not owns:
            return 0
        with jobs.connection() as database:
            claimed = database.execute(
                """UPDATE jobs SET status = 'running', stage = 'starting'
                   WHERE id = ? AND attempt = ? AND status = 'queued'""", (job_id, attempt),
            ).rowcount
        if not claimed:
            return 0
        try:
            cancelled = False
            with windows_job(attempt, owner=True) as stop_windows:
                engine = spawn(jobs.root, directory, "_engine", job_id, attempt)
                try:
                    with jobs.connection() as database:
                        database.execute(
                            "UPDATE jobs SET engine_pid = ? WHERE id = ? AND attempt = ? AND status = 'running'",
                            (engine.pid, job_id, attempt),
                        )
                    while engine.poll() is None:
                        row = jobs.row(job_id)
                        if row["attempt"] != attempt or row["cancel_requested"]:
                            stop_engine(engine, stop_windows)
                            cancelled = True
                            break
                        time.sleep(0.15)
                finally:
                    if engine.poll() is None or (os.name != "nt" and group_exists(engine.pid)):
                        stop_engine(engine, stop_windows)
            cleanup_staging(directory)
            if cancelled:
                jobs.finish(job_id, attempt, "cancelled")
                return 0
            receipt = directory / "engine-result.json"
            if not receipt.is_file():
                raise RuntimeError(f"Reconstruction worker exited with code {engine.returncode}. See worker.log.")
            result = json.loads(receipt.read_text(encoding="utf-8"))
            if engine.returncode != 0 or result.get("error"):
                raise RuntimeError(result.get("error") or f"Reconstruction worker exited with code {engine.returncode}.")
            output = attempt_output(directory, "scene.ply", b"ply")
            thumbnail = attempt_output(directory, "thumbnail.jpg", b"\xff\xd8")
            jobs.finish(job_id, attempt, "succeeded", warnings=result.get("warnings", ()),
                        output=output, thumbnail=thumbnail)
            return 0
        except Exception as error:
            traceback.print_exc()
            if os.name != "nt" and group_exists(jobs.row(job_id)["engine_pid"]):
                # A live process group must finish before a retry can publish another result.
                print(f"Reconstruction supervisor stopped: {error}", file=sys.stderr, flush=True)
                return 1
            with lock_file(directory / "engine.lock") as stopped:
                if not stopped:
                    return 1
                cleanup_staging(directory)
                jobs.finish(job_id, attempt, "failed", error=str(error) or error.__class__.__name__)
            return 1


def watch_supervisor(directory: Path, done) -> None:
    while not done.wait(0.4):
        with lock_file(directory / "supervisor.lock") as gone:
            if gone:
                # This engine was launched in its own POSIX session.
                os.killpg(os.getpgrp(), signal.SIGKILL)
                return


def run_engine(jobs: Jobs, job_id: str, attempt: str) -> int:
    directory = jobs.directory(job_id, attempt)
    deadline = time.monotonic() + 20
    row = jobs.row(job_id)
    while row["attempt"] == attempt and row["status"] == "running" and not row["engine_pid"]:
        if time.monotonic() >= deadline:
            return 1
        time.sleep(0.05)
        row = jobs.row(job_id)
    if row["attempt"] != attempt or row["status"] != "running" or row["cancel_requested"]:
        return 1
    if os.name != "nt" and os.getpgrp() != row["engine_pid"]:
        return 1
    with lock_file(directory / "engine.lock") as owns:
        if not owns:
            return 1

        last_stage = ""
        last_update = 0.0

        def progress(stage: str, amount: float) -> None:
            nonlocal last_stage, last_update
            now = time.monotonic()
            if stage == last_stage and now - last_update < 0.15:
                return
            amount = float(amount)
            if not math.isfinite(amount):
                raise ValueError("Invalid progress value from reconstruction.")
            with jobs.connection() as database:
                database.execute(
                    """UPDATE jobs SET stage = ?, progress = MAX(progress, ?)
                       WHERE id = ? AND attempt = ? AND status = 'running' AND cancel_requested = 0""",
                    (str(stage), max(0, min(0.99, amount)), job_id, attempt),
                )
            last_stage, last_update = stage, now

        from threading import Event, Thread
        done = Event()
        try:
            with windows_job(attempt, owner=False):
                if os.name != "nt":
                    Thread(target=watch_supervisor, args=(directory, done), daemon=True).start()
                payload = read_payload(row["payload"])
                available_media(payload["media"])
                media = [Path(filename) for filename in payload["media"]]
                if len(media) == 1 and not is_video(media[0]):
                    from .preview import reconstruct
                else:
                    from .multiview import reconstruct
                result = reconstruct(media, payload["subject"], payload["quality"], directory, progress)
            error = False
        except Exception as exception:
            traceback.print_exc()
            result = {"error": str(exception) or exception.__class__.__name__}
            error = True
        finally:
            done.set()
        temporary = directory / "engine-result.tmp"
        temporary.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
        os.replace(temporary, directory / "engine-result.json")
        return int(error)
