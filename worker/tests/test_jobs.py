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
from pathlib import Path
import subprocess
import sys

def reconstruct(photos, subject, quality, workdir, progress):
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
        for name in ("__init__.py", "__main__.py", "paths.py", "jobs.py"):
            shutil.copyfile(actual / name, pkg / name)
        for name in ("preview.py", "multiview.py"):
            (pkg / name).write_text(STUB, encoding="utf-8")
        self.env = {**os.environ, "PHOTO_SPLAT_HOME": str(self.root), "PYTHONPATH": str(self.base)}

    def call(self, action, payload=None, *, checked=True):
        command = subprocess.run(
            [sys.executable, "-m", "splatstudio", action], cwd=self.base, env=self.env,
            capture_output=True, text=True, input=json.dumps(payload or {}), timeout=10,
        )
        self.assertEqual(command.returncode, 0 if checked else 1, command.stdout + command.stderr)
        self.assertEqual(command.stderr, "")
        return json.loads(command.stdout)

    def photo(self, name):
        result = self.base / f"{name}.jpg"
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
        job, _ = self.submit("wait")
        self.until(job, lambda j: j["stage"] == "fake-engine")
        engine_pid = Jobs(self.root).row(job["id"])["engine_pid"]
        self.assertEqual(os.getpgid(engine_pid), engine_pid)
        parent_pid = int(subprocess.check_output(["ps", "-o", "ppid=", "-p", str(engine_pid)], text=True))
        command = subprocess.check_output(["ps", "-o", "command=", "-p", str(parent_pid)], text=True)
        self.assertIn(f"splatstudio _supervise {job['id']}", command)
        os.kill(parent_pid, signal.SIGKILL)
        failed = self.until(job, lambda j: j["status"] == "failed")
        self.assertIn("interrupted", failed["error"])
        self.assertFalse(group_exists(engine_pid))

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
