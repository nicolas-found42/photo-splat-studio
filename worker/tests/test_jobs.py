import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from splatstudio.jobs import Jobs, group_exists
from splatstudio.paths import asset, register_installation


STUB = '''
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from .video import is_video

def reconstruct(photos, subject, quality, workdir, progress):
    clips = [p for p in photos if is_video(p)]
    if clips:
        assert ENGINE == "multiview"
        staging = Path(tempfile.mkdtemp(prefix=".multiview-", dir=workdir))
        (staging / "sampled-frame.jpg").write_bytes(b"temporary video frame")
        (workdir / "keep.txt").write_text("not engine staging", encoding="utf-8")
        videos = [{"filename": p.name, "selected_frames": 3} for p in clips]
        receipt = {"frame_count": len(clips) * 3, "videos": videos}
        temp = workdir / "video-sampling.tmp"
        temp.write_text(json.dumps(receipt), encoding="utf-8")
        temp.replace(workdir / "video-sampling.json")
    if photos[0].stem == "wait":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        progress("fake-engine", 0.1)
        child.wait()
    else:
        progress("fake-engine", 0.1)
    if photos[0].stem == "fail":
        raise RuntimeError("Fixture deliberately failed")
    if photos[0].stem != "no-output":
        (workdir / "scene.ply").write_bytes(b"ply\\nformat ascii 1.0\\nend_header\\n")
    (workdir / "thumbnail.jpg").write_bytes(bytes.fromhex("ffd8ffd9"))
    return {"warnings": [subject, quality, str(len(photos))]}
'''


class JobsTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "user-data"
        pkg = self.base / "splatstudio"
        pkg.mkdir()
        actual = Path(__file__).resolve().parents[1] / "splatstudio"
        for name in ("__init__.py", "__main__.py", "paths.py", "jobs.py", "video.py"):
            shutil.copyfile(actual / name, pkg / name)
        for engine in ("preview", "multiview"):
            (pkg / f"{engine}.py").write_text(f"ENGINE = {engine!r}\n" + STUB, encoding="utf-8")
        self.env = {**os.environ, "PHOTO_SPLAT_HOME": str(self.root), "PYTHONPATH": str(self.base)}

    def call(self, action, payload=None, *, checked=True):
        command = subprocess.run(
            [sys.executable, "-m", "splatstudio", action], cwd=self.base, env=self.env,
            capture_output=True, text=True, input=json.dumps(payload or {}), timeout=10,
        )
        self.assertEqual(command.returncode, 0 if checked else 1, command.stdout + command.stderr)
        self.assertEqual(command.stderr, "")
        return json.loads(command.stdout)

    def photo(self, name, suffix=".jpg"):
        result = self.base / f"{name}{suffix}"
        result.touch()
        return str(result)

    def submit(self, *names, subject="object", quality="standard"):
        args = {"request_id": str(uuid4()), "subject": subject, "quality": quality,
                "photos": [self.photo(name) for name in names]}
        return self.call("submit", args)["job"], args

    def until(self, job, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.call("get", {"id": job["id"]})["job"]
            if predicate(job):
                return job
            time.sleep(0.05)
        self.fail(f"Worker did not reach expected status: {job}")

    def test_handoff_and_idempotent_submission(self):
        self.assertEqual(self.call("info")["protocol"], 1)
        job, args = self.submit("å photo", "another", subject="room", quality="high")
        self.assertEqual(self.call("submit", args)["job"]["id"], job["id"])
        finished = self.until(job, lambda j: j["status"] == "succeeded")
        self.assertEqual(finished["warnings"], ["room", "high", "2"])
        self.assertEqual(finished["progress"], 1)
        self.assertEqual(finished["input_count"], 2)
        self.assertEqual(finished["input_mode"], "multi_photo")
        self.assertEqual(finished["photo_count"], 2)
        self.assertEqual(finished["video_count"], 0)
        self.assertNotIn("frame_count", finished)
        saved = json.loads(Jobs(self.root).row(job["id"])["payload"])
        self.assertEqual(saved["photos"], args["photos"])
        self.assertEqual(self.call("sources", {"id": job["id"]})["media"], args["photos"])
        new_api = {key: value for key, value in args.items() if key != "photos"}
        self.assertEqual(self.call("submit", {**new_api, "media": args["photos"]})["job"], finished)
        for name in ("output_path", "thumbnail_path"):
            self.assertTrue(Path(finished[name]).is_relative_to(self.root))
            self.assertTrue(Path(finished[name]).is_file())
        self.assertEqual(self.call("list")["jobs"], [finished])
        self.assertIn("different", self.call("submit", {**args, "quality": "standard"}, checked=False)["error"])
        Path(args["photos"][0]).unlink()
        self.assertEqual(self.call("submit", args)["job"], finished)
        Path(finished["output_path"]).unlink()
        lost = self.call("get", {"id": job["id"]})["job"]
        self.assertEqual(lost["status"], "failed")
        self.assertIn("missing", lost["error"])
        self.assertIsNone(lost["output_path"])

    def test_video_and_mixed_always_use_multiview(self):
        one = self.photo("first video", ".MOV")
        another = self.photo("second video", ".webm")
        still = self.photo("reference photo")
        for paths, counts, mode in (
            ([one], (0, 1), "video"),
            ([another, one], (0, 2), "video"),
            ([still, one], (1, 1), "mixed"),
        ):
            with self.subTest(mode=mode, files=paths):
                args = {"request_id": str(uuid4()), "subject": "room", "quality": "standard",
                        "media": paths}
                job = self.call("submit", args)["job"]
                completed = self.until(job, lambda item: item["status"] in ("succeeded", "failed"))
                self.assertEqual(completed["status"], "succeeded", completed)
                self.assertEqual(self.call("sources", {"id": job["id"]})["media"], paths)
                self.assertEqual(completed["input_mode"], mode)
                self.assertEqual((completed["photo_count"], completed["video_count"]), counts)
                self.assertEqual(completed["input_count"], len(paths))
                self.assertEqual(completed["frame_count"], counts[1] * 3)
                self.assertEqual(len(completed["videos"]), counts[1])
                self.assertEqual(completed["warnings"], ["room", "standard", str(len(paths))])

    def test_media_validation_and_legacy_path_compatibility(self):
        photo = self.photo("legacy filename", ".unusual")
        args = {"request_id": str(uuid4()), "subject": "room", "quality": "standard"}
        error = self.call("submit", {**args, "media": [photo]}, checked=False)["error"]
        self.assertIn("Unsupported", error)
        old = self.call("submit", {**args, "photos": [photo]})["job"]
        finished = self.until(old, lambda item: item["status"] == "succeeded")
        self.assertEqual(finished["input_mode"], "single_photo")
        self.assertEqual(self.call("submit", {**args, "media": [photo]})["job"], finished)

        valid = self.photo("clip", ".mp4")
        error = self.call("submit", {**args, "media": [valid], "photos": [photo]}, checked=False)["error"]
        self.assertIn("one media selection", error)
        Path(valid).unlink()
        error = self.call("submit", {**args, "request_id": str(uuid4()), "media": [valid]}, checked=False)["error"]
        self.assertIn("Video is missing", error)

    def test_sampling_visible_before_completion_and_after_cancellation_or_failure(self):
        args = {"request_id": str(uuid4()), "quality": "standard",
                "media": [self.photo("wait", ".mp4")]}
        job = self.call("submit", args)["job"]
        staged = self.until(job, lambda item: item["stage"] == "fake-engine")
        self.assertEqual(staged["status"], "running")
        self.assertEqual(staged["subject"], "auto")
        self.assertEqual(staged["frame_count"], 3)
        store = Jobs(self.root)
        row = store.row(job["id"])
        first_directory = store.directory(job["id"], row["attempt"])
        self.assertEqual(len(list(first_directory.glob(".multiview-*/sampled-frame.jpg"))), 1)
        self.call("cancel", {"id": job["id"]})
        cancelled = self.until(job, lambda item: item["status"] == "cancelled")
        self.assertEqual(cancelled["frame_count"], 3)
        self.assertEqual(cancelled["videos"][0]["filename"], "wait.mp4")
        self.assertIsNone(cancelled["output_path"])
        self.assertFalse(list(first_directory.glob(".multiview-*")))
        self.assertTrue((first_directory / "video-sampling.json").is_file())
        self.assertTrue((first_directory / "keep.txt").is_file())
        self.assertTrue(Path(args["media"][0]).is_file())

        repeat = self.call("submit", {**args, "subject": "auto"})["job"]
        self.assertEqual(repeat["id"], job["id"])
        self.assertEqual(repeat["status"], "cancelled")
        self.call("retry", {"id": job["id"]})
        retried = self.until(job, lambda item: item["stage"] == "fake-engine")
        retry_directory = store.directory(job["id"], store.row(job["id"])["attempt"])
        self.assertNotEqual(first_directory, retry_directory)
        self.assertEqual(retried["subject"], "auto")
        self.assertEqual(len(list(retry_directory.glob(".multiview-*/sampled-frame.jpg"))), 1)
        self.call("cancel", {"id": job["id"]})
        self.until(job, lambda item: item["status"] == "cancelled")
        self.assertFalse(list(retry_directory.glob(".multiview-*")))

        failed_job = self.call("submit", {**args, "request_id": str(uuid4()),
                                          "media": [self.photo("fail", ".mov")]})["job"]
        failed = self.until(failed_job, lambda item: item["status"] == "failed")
        self.assertEqual(failed["frame_count"], 3)
        self.assertEqual(failed["videos"][0]["filename"], "fail.mov")
        self.assertIn("Fixture deliberately failed", failed["error"])

    def test_concurrent_submit_reuses_single_attempt(self):
        args = {"request_id": str(uuid4()), "photos": [self.photo("same")],
                "subject": "room", "quality": "standard"}
        command = [sys.executable, "-m", "splatstudio", "submit"]
        clients = []
        for _ in range(2):
            clients.append(subprocess.Popen(
                command, cwd=self.base, env=self.env, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ))
        for client in clients:
            client.stdin.write(json.dumps(args))
            client.stdin.close()
        responses = []
        for client in clients:
            client.stdin = None
            stdout, stderr = client.communicate(timeout=10)
            self.assertEqual(client.returncode, 0, stdout + stderr)
            responses.append(json.loads(stdout)["job"])
        self.assertEqual({job["id"] for job in responses}, {args["request_id"]})
        self.until(responses[0], lambda job: job["status"] == "succeeded")
        self.assertEqual(len(list((self.root / "jobs" / args["request_id"]).iterdir())), 1)

    def test_cancel_running_attempt_and_retry(self):
        job, _ = self.submit("wait")
        running = self.until(job, lambda j: j["stage"] == "fake-engine")
        self.assertEqual(running["status"], "running")
        store = Jobs(self.root)
        original = store.row(job["id"])
        self.call("cancel", {"id": job["id"]})
        cancelled = self.until(job, lambda j: j["status"] == "cancelled")
        self.assertIsNone(cancelled["output_path"])
        if os.name != "nt":
            self.assertFalse(group_exists(original["engine_pid"]))
        original_attempt = original["attempt"]
        self.call("retry", {"id": job["id"]})
        self.assertNotEqual(store.row(job["id"])["attempt"], original_attempt)
        self.call("cancel", {"id": job["id"]})
        self.until(job, lambda j: j["status"] == "cancelled")

    @unittest.skipIf(os.name == "nt", "POSIX supervisor and process group")
    def test_supervisor_crash_does_not_leave_an_active_engine(self):
        args = {"request_id": str(uuid4()), "quality": "standard", "media": [self.photo("wait", ".mov")]}
        job = self.call("submit", args)["job"]
        self.until(job, lambda j: j["stage"] == "fake-engine")
        store = Jobs(self.root)
        row = store.row(job["id"])
        attempt_dir = store.directory(job["id"], row["attempt"])
        self.assertEqual(len(list(attempt_dir.glob(".multiview-*/sampled-frame.jpg"))), 1)
        engine_pid = row["engine_pid"]
        self.assertEqual(os.getpgid(engine_pid), engine_pid)
        parent_pid = int(subprocess.check_output(["ps", "-o", "ppid=", "-p", str(engine_pid)], text=True))
        command = subprocess.check_output(["ps", "-o", "command=", "-p", str(parent_pid)], text=True)
        self.assertIn(f"splatstudio _supervise {job['id']}", command)
        os.kill(parent_pid, signal.SIGKILL)
        failed = self.until(job, lambda j: j["status"] == "failed")
        self.assertIn("interrupted", failed["error"])
        self.assertFalse(group_exists(engine_pid))
        self.assertFalse(list(attempt_dir.glob(".multiview-*")))
        self.assertEqual(failed["frame_count"], 3)
        self.assertTrue(Path(args["media"][0]).is_file())

    def test_missing_validated_output_and_interruption(self):
        job, _ = self.submit("no-output")
        failed = self.until(job, lambda j: j["status"] == "failed")
        self.assertIn("scene.ply", failed["error"])
        store = Jobs(self.root)
        with store.connection() as database:
            database.execute("UPDATE jobs SET status = 'running', engine_pid = NULL WHERE id = ?", (job["id"],))
        reopened = self.call("get", {"id": job["id"]})["job"]
        self.assertEqual(reopened["status"], "failed")
        self.assertIn("interrupted", reopened["error"])

    def test_invalid_request_and_installation_registration(self):
        bad = {"request_id": str(uuid4()), "photos": ["relative.jpg"], "subject": "object", "quality": "high"}
        self.assertIn("absolute", self.call("submit", bad, checked=False)["error"])
        with patch.object(sys, "frozen", True, create=True):
            executable = register_installation(self.root)
        saved = json.loads((self.root / "installation.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"protocol": 1, "worker": str(executable)})
        with patch.dict(os.environ, {"PHOTO_SPLAT_ASSETS": str(self.base)}):
            self.assertEqual(asset("depth-dynamic.onnx"), self.base / "depth-dynamic.onnx")
            with self.assertRaises(ValueError):
                asset("../escape")
