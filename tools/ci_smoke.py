"""Run real reconstruction through the installed worker and validate its output."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import time
import uuid

from PIL import Image


def make_fixture(path):
    width, height = 352, 288
    pixels = []
    for y in range(height):
        for x in range(width):
            u, v = (x - width / 2) / 111, (y - height / 2) / 98
            radius = u * u + v * v
            if radius < 1:
                z = math.sqrt(1 - radius)
                light = max(0.0, (-0.45 * u - 0.35 * v + 0.8 * z))
                bands = math.sin((u + 0.3 * v) * 23) * math.sin(v * 17)
                gray = round(51 + 128 * light + 12 * bands)
                pixels.append((gray + 32, gray + 17, gray))
            else:
                gray = round(31 + 23 * (1 - y / height))
                pixels.append((gray, gray + 9, gray + 22))
    image = Image.new("RGB", (width, height))
    image.putdata(pixels)
    image.save(path)


def check_ply(path):
    """Read the Gaussian vertex schema and every float from the emitted PLY."""
    with path.open("rb") as stream:
        header = []
        for _ in range(256):
            line = stream.readline(256).strip()
            if line == b"end_header":
                break
            if not line:
                raise ValueError("Missing PLY header")
            header.append(line.decode("ascii"))
        else:
            raise ValueError("PLY header exceeded 256 lines")
        if header[:2] != ["ply", "format binary_little_endian 1.0"]:
            raise ValueError(f"Unexpected PLY format: {header[:2]}")
        vertex_line = next(line for line in header if line.startswith("element vertex "))
        rows = int(vertex_line.split()[-1])
        if not 16 <= rows <= 5_000_000:
            raise ValueError(f"Unexpected vertex count: {rows}")
        names = []
        for line in header[header.index(vertex_line) + 1 :]:
            if line.startswith("element "):
                break
            if line.startswith("property "):
                _, storage, name = line.split()
                if storage not in {"float", "float32"}:
                    raise ValueError(f"Unexpected storage for {name}: {storage}")
                names.append(name)
        required = {
            "x", "y", "z", "opacity",
            "scale_0", "scale_1", "scale_2",
            "rot_0", "rot_1", "rot_2", "rot_3",
            "f_dc_0", "f_dc_1", "f_dc_2",
        }
        if required - set(names):
            raise ValueError(f"Missing Gaussian fields: {sorted(required - set(names))}")
        expected = rows * len(names) * 4
        values = stream.read(expected)
        if len(values) != expected:
            raise ValueError(f"PLY vertex data truncated: expected {expected}, read {len(values)}")
        xyz = [names.index(name) for name in ("x", "y", "z")]
        low = [math.inf] * 3
        high = [-math.inf] * 3
        for row in struct.iter_unpack(f"<{len(names)}f", values):
            if not all(map(math.isfinite, row)):
                raise ValueError("PLY contains nonfinite Gaussian values")
            for axis, column in enumerate(xyz):
                low[axis] = min(low[axis], row[column])
                high[axis] = max(high[axis], row[column])
        if sum(maximum > minimum for minimum, maximum in zip(low, high)) < 2:
            raise ValueError("PLY positions are degenerate")
    return {"vertices": rows, "fields": len(names), "bytes": path.stat().st_size}


def invoke(command, action, payload, environment, cwd):
    proc = subprocess.run(
        [*command, *([action] if action else [])],
        input=json.dumps(payload),
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=cwd,
        env=environment,
        timeout=45,
    )
    if proc.returncode:
        raise RuntimeError(f"worker {action} exited {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"worker {action} did not return JSON\n{proc.stdout}\n{proc.stderr}") from error


def run_job(command, photos, environment, timeout, staging):
    request = {
        "photos": [str(photo) for photo in photos],
        "subject": "object",
        "quality": "standard",
        "request_id": str(uuid.uuid4()),
    }
    job = invoke(command, "submit", request, environment, staging)["job"]
    job_id = job["id"]
    last = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = job["status"]
        state = status, job.get("stage")
        if state != last:
            print(f"{job_id} {state}", flush=True)
            last = state
        if status == "succeeded":
            return job
        if status in {"failed", "cancelled"}:
            raise RuntimeError(f"reconstruction did not succeed: {job!r}")
        time.sleep(1)
        job = invoke(command, "get", {"id": job_id}, environment, staging)["job"]
    raise TimeoutError(f"reconstruction exceeded {timeout}s, last job: {job!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--photo", type=Path, action="append", default=[])
    args = parser.parse_args()
    worker = args.worker.resolve(strict=True)
    proof = args.proof.resolve()
    proof.mkdir(parents=True, exist_ok=False)
    staging = proof / "Local stage café"
    staging.mkdir()
    data_root = staging / "worker data"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment.pop("PHOTO_SPLAT_ASSETS", None)
    environment.update({
        "PHOTO_SPLAT_HOME": str(data_root),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "OMP_NUM_THREADS": "2",
        "PYTHONIOENCODING": "utf-8",
    })

    worker_command = [str(worker)]
    if args.desktop:
        command = [str(args.desktop.resolve(strict=True)), "--smoke"]
        info = invoke(command, "", {}, environment, staging)
    else:
        command = worker_command
        info = invoke(command, "info", {}, environment, staging)
    if not worker.samefile(info["worker"]):
        raise RuntimeError(f"Worker self-report names an unexpected executable: {info!r}")
    health = invoke(worker_command, "health", {}, environment, staging)
    if health.get("pycolmap") != "4.2.1" or health.get("protocol") != info.get("protocol"):
        raise RuntimeError(f"Unexpected packaged worker diagnostics: {health!r}")
    print("Worker diagnostics:", json.dumps(health), flush=True)
    photos = [photo.resolve(strict=True) for photo in args.photo]
    if not photos:
        photo = staging / "Synthetic subject café.png"
        make_fixture(photo)
        photos.append(photo)

    job = run_job(command, photos, environment, args.timeout, staging)
    generated = Path(job["output_path"]).resolve(strict=True)
    if not generated.is_relative_to(data_root.resolve()):
        raise RuntimeError(f"Worker wrote outside its declared data root: {generated}")
    stats = check_ply(generated)
    shutil.copy2(generated, proof / "installed-smoke.ply")
    (proof / "installed-smoke.json").write_text(
        json.dumps({"info": info, "health": health, "job": job, "ply": stats}, indent=2) + "\n",
        encoding="utf-8",
    )
    print("Validated installed reconstruction:", json.dumps(stats))


if __name__ == "__main__":
    main()
