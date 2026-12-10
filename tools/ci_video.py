"""Check H.264 rotation and retained frames through a packaged desktop video job."""
import argparse
import json
import os
from pathlib import Path
import random
import time
import uuid

import av
from PIL import Image, ImageDraw

from ci_smoke import invoke


FPS = 12
FRAMES_PER_VIEW = 9
ROTATION = 90
JOB_STATES = {"succeeded", "failed", "cancelled"}


def synthetic_views():
    """Make eight sharp, distinct views without downloading source media."""
    for view in range(8):
        randomizer = random.Random(1117 + view)
        image = Image.new("RGB", (320, 432), (17 + 20 * view, 32, 61))
        canvas = ImageDraw.Draw(image)
        for _ in range(380):
            x, y = randomizer.randrange(320), randomizer.randrange(432)
            color = tuple(randomizer.randrange(32, 225) for _ in range(3))
            radius = randomizer.randrange(2, 12)
            canvas.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
        canvas.line((25, 42, 280, 373 - 18 * view), fill=(240, 200, 47), width=12)
        yield image


def encode_views(path, images):
    """Encode ordered upright views as rotated H.264 samples in an MP4 container."""
    views = [image.transpose(Image.Transpose.ROTATE_270) for image in images]
    encoded_width, encoded_height = views[0].size
    with av.open(str(path), "w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=FPS)
        stream.width, stream.height = encoded_width, encoded_height
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset": "ultrafast", "crf": "16", "threads": "1"}
        stream.set_display_rotation(ROTATION)
        for image in views:
            if image.size != (encoded_width, encoded_height):
                raise ValueError("Every source view must have matching even dimensions")
            for _ in range(FRAMES_PER_VIEW):
                frame = av.VideoFrame.from_image(image)
                container.mux(stream.encode(frame))
        container.mux(stream.encode())

    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        if stream.codec_context.name != "h264":
            raise RuntimeError("Generated fixture did not contain H.264")
        decoded = 0
        for frame in container.decode(stream):
            if frame.rotation % 360 != ROTATION or (frame.width, frame.height) != (
                encoded_width, encoded_height,
            ):
                raise RuntimeError("Fixture did not preserve encoded dimensions and rotation")
            decoded += 1
        if decoded != len(views) * FRAMES_PER_VIEW:
            raise RuntimeError(f"Fixture has an unexpected H.264 frame count: {decoded}")
    return {
        "codec": "h264", "container": "mp4", "fps": FPS, "decoded_frames": decoded,
        "encoded_width": encoded_width, "encoded_height": encoded_height,
        "width": encoded_height, "height": encoded_width, "rotation_degrees": ROTATION,
    }


def verify_sampling(job, clip, expected):
    videos = job["videos"]
    if (
        job["input_mode"] != "video" or job["subject"] != "auto" or job["video_count"] != 1
        or job["photo_count"] != 0 or job["input_count"] != 1 or len(videos) != 1
    ):
        raise RuntimeError(f"Packaged job did not retain its video-only input: {job!r}")
    source = videos[0]
    selected = source["frames"]
    count = len(selected)
    if source["filename"] != clip.name:
        raise RuntimeError(f"Sampling receipt refers to a different clip: {source!r}")
    if source["decoded_frames"] != expected["decoded_frames"]:
        raise RuntimeError(f"Packaged decoder did not read the complete H.264 fixture: {source!r}")
    if not (3 <= count == job["frame_count"] == source["selected_frames"]
            <= source["analyzed_frames"] <= source["decoded_frames"]):
        raise RuntimeError(f"Unexpected frame selection counts: {source!r}")
    if count >= source["decoded_frames"]:
        raise RuntimeError("Sampler reported every decoded frame as a selected view")

    indexes = [frame["frame_index"] for frame in selected]
    timestamps = [frame["timestamp_seconds"] for frame in selected]
    if (
        sorted(set(indexes)) != indexes
        or indexes[0] < 0 or indexes[-1] >= expected["decoded_frames"]
        or len({index // FRAMES_PER_VIEW for index in indexes}) < 3
        or sorted(set(timestamps)) != timestamps
        or timestamps[0] < 0 or timestamps[-1] > source["duration_seconds"] + 1e-6
    ):
        raise RuntimeError(f"Selected frames did not span distinct source views: {source!r}")
    for frame in selected:
        if any(frame[key] != expected[key] for key in (
            "encoded_width", "encoded_height", "width", "height",
        )) or frame["rotation_degrees"] % 360 != expected["rotation_degrees"]:
            raise RuntimeError(f"Packaged decoder did not apply the MP4 display rotation: {frame!r}")
    return source


def await_sampling(command, job, environment, cwd):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if job.get("frame_count") and job.get("videos"):
            return job
        if job["status"] in JOB_STATES:
            raise RuntimeError(f"Job stopped before recording its selected video frames: {job!r}")
        time.sleep(0.4)
        job = invoke(command, "get", {"id": job["id"]}, environment, cwd)["job"]
    raise TimeoutError(f"Packaged job did not produce a video sampling receipt: {job!r}")


def stop_diagnostic_job(command, job_id, environment, cwd):
    job = invoke(command, "get", {"id": job_id}, environment, cwd)["job"]
    if job["status"] in JOB_STATES:
        return job
    invoke(command, "cancel", {"id": job_id}, environment, cwd)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        job = invoke(command, "get", {"id": job_id}, environment, cwd)["job"]
        if job["status"] in JOB_STATES:
            return job
        time.sleep(0.3)
    raise TimeoutError(f"Packaged diagnostic job did not stop: {job!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    args = parser.parse_args()
    proof = args.proof.resolve()
    proof.mkdir(parents=True)
    clip = proof / "Phone video café.mp4"
    expected = encode_views(clip, list(synthetic_views()))
    environment = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "PHOTO_SPLAT_ASSETS"):
        environment.pop(name, None)
    environment.update({
        "PHOTO_SPLAT_HOME": str(proof / "worker data"),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "OMP_NUM_THREADS": "2",
    })
    command = [str(args.desktop.resolve(strict=True)), "--smoke"]
    info = invoke(command, "", {}, environment, proof)
    if not args.worker.samefile(info["worker"]):
        raise RuntimeError(f"Desktop loaded an unexpected worker: {info!r}")
    request = {
        "media": [str(clip)], "quality": "standard",
        "request_id": str(uuid.uuid4()),
    }
    job = invoke(command, "submit", request, environment, proof)["job"]
    try:
        sampled = await_sampling(command, job, environment, proof)
        receipt = {
            "fixture": expected,
            "subject": sampled["subject"],
            "sampling": verify_sampling(sampled, clip, expected),
        }
    finally:
        stopped = stop_diagnostic_job(command, job["id"], environment, proof)
    if stopped.get("frame_count") != sampled["frame_count"] or stopped.get("videos") != sampled["videos"]:
        raise RuntimeError("Selected-frame receipt did not survive the job reaching a terminal state")
    receipt["status_after_sampling"] = stopped["status"]
    receipt["stage_after_sampling"] = stopped["stage"]
    if stopped.get("error"):
        receipt["error_after_sampling"] = stopped["error"]
    (proof / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print("Validated installed H.264 video intake:", json.dumps(receipt))


if __name__ == "__main__":
    main()
