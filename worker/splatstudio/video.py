"""Read local video and select a bounded set of sharp source frames."""

from __future__ import annotations

import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# Force the input demuxer instead of allowing a disguised playlist to probe as
# an unrelated format. A file handle and the nested-I/O veto keep input local.
CONTAINER_FORMATS = {
    ".mp4": "mov",
    ".mov": "mov",
    ".m4v": "mov",
    ".webm": "matroska",
    ".mkv": "matroska",
    ".avi": "avi",
}
VIDEO_SUFFIXES = frozenset(CONTAINER_FORMATS)
MAX_CLIPS = 8
MAX_DURATION_SECONDS = 180
MAX_DECODED_FRAMES = 14_400
MAX_PIXELS = 16_777_216
MAX_FILE_BYTES = 4 * 1024**3
MAX_DECODE_SECONDS = 150
MAX_CANDIDATES = 720
SIGNATURE_SIZE = 48


@dataclass(frozen=True)
class VideoView:
    path: Path
    timestamp_seconds: float
    frame_index: int
    encoded_width: int
    encoded_height: int
    width: int
    height: int
    rotation_degrees: int


@dataclass(frozen=True)
class VideoSample:
    frames: tuple[VideoView, ...]
    decoded_frames: int
    analyzed_frames: int
    duration_seconds: float


@dataclass(frozen=True)
class _Candidate:
    view: VideoView
    signature: np.ndarray
    sharpness: float


def is_video(path: Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_SUFFIXES


def _deny_external_io(*_args, **_kwargs):
    raise OSError("A video cannot reference external media.")


def image_signature(image) -> np.ndarray:
    """Low-resolution luminance for finding repeat frames, tolerant of exposure changes."""
    from PIL import Image

    gray = image.convert("L").resize(
        (SIGNATURE_SIZE, SIGNATURE_SIZE), Image.Resampling.BILINEAR
    )
    return _center_signature(np.asarray(gray))


def _center_signature(luma: np.ndarray) -> np.ndarray:
    luma = luma.astype(np.float32)
    return luma - luma.mean()


def same_view(first: np.ndarray, second: np.ndarray) -> bool:
    return float(np.abs(first - second).mean()) < 1.35


def _frame_signature(frame, rotation: int) -> np.ndarray:
    luma = frame.to_ndarray(width=SIGNATURE_SIZE, height=SIGNATURE_SIZE, format="gray")
    return _center_signature(np.rot90(luma, rotation // 90))


def _sharpness(signature: np.ndarray) -> float:
    center = signature[1:-1, 1:-1]
    edges = (
        signature[2:, 1:-1]
        + signature[:-2, 1:-1]
        + signature[1:-1, 2:]
        + signature[1:-1, :-2]
        - 4 * center
    )
    return float(np.square(edges).mean())


def _frame_size(width: int, height: int) -> None:
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise RuntimeError("Use a video recorded at 4K or lower.")


def _duration(container, stream, time_base: int) -> float:
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return container.duration / time_base
    return 0.0


def _save_candidate(
    frame, path: Path, resolution: int, rotation: int
) -> tuple[int, int]:
    from PIL import Image

    scale = min(1.0, resolution / max(frame.width, frame.height))
    width, height = (
        max(1, round(dimension * scale)) for dimension in (frame.width, frame.height)
    )
    image = frame.reformat(width, height, format="rgb24").to_image()
    if rotation:
        transform = {
            90: Image.Transpose.ROTATE_90,
            180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_270,
        }
        image = image.transpose(transform[rotation])
    image.save(path, "JPEG", quality=95, subsampling=0)
    return image.size


def _select(candidates: list[_Candidate], limit: int) -> list[VideoView]:
    distinct: list[_Candidate] = []
    # Visit time in order to prefer the first occurrence of a repeated viewpoint.
    for candidate in candidates:
        if not any(
            same_view(candidate.signature, prior.signature) for prior in distinct
        ):
            distinct.append(candidate)

    if len(distinct) <= limit:
        return [candidate.view for candidate in distinct]
    if limit == 1:
        return [max(distinct, key=lambda candidate: candidate.sharpness).view]
    return [
        distinct[round(step * (len(distinct) - 1) / (limit - 1))].view
        for step in range(limit)
    ]


def sample_video(
    path: Path, destination: Path, *, limit: int, resolution: int
) -> VideoSample:
    """Extract representative, upright JPEG frames from a local clip in presentation order."""
    import av

    if limit < 1 or resolution < 1:
        raise ValueError("Frame limit and resolution must be positive.")
    path = Path(path)
    format_name = CONTAINER_FORMATS.get(path.suffix.lower())
    if format_name is None:
        raise RuntimeError(f"Unsupported video format: {path.name}")
    destination.mkdir(parents=True, exist_ok=True)

    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise RuntimeError("Select a local video up to 4 GB.")

        with (
            tempfile.TemporaryDirectory(
                prefix=".frames-", dir=destination
            ) as directory,
            path.open("rb") as source,
            av.open(
                source,
                format=format_name,
                io_open=_deny_external_io,
                container_options={"enable_drefs": "0", "use_absolute_path": "0"},
                timeout=(10.0, 15.0),
            ) as container,
        ):
            stream = next(
                (
                    item
                    for item in container.streams.video
                    if not item.disposition & item.disposition.attached_pic
                ),
                None,
            )
            if stream is None:
                raise RuntimeError("No readable video track was found.")
            stream.codec_context.thread_count = 2
            _frame_size(stream.codec_context.width, stream.codec_context.height)
            duration = _duration(container, stream, av.time_base)
            if duration > MAX_DURATION_SECONDS:
                raise RuntimeError(
                    f"Trim the video to {MAX_DURATION_SECONDS} seconds or less."
                )
            rate = float(stream.guessed_rate or 30)
            period = 1 / rate if 0 < rate <= 240 else 1 / 30
            # Very short clips need smaller bins so even two adjacent frames can survive.
            minimum_bucket = max(period * 0.95, min(0.10, duration / 8))
            bucket_width = (
                max(minimum_bucket, duration / (limit * 3)) if duration > 0 else 0.25
            )
            probe_interval = min(0.20, bucket_width / 3)
            deadline = time.monotonic() + MAX_DECODE_SECONDS
            decoded = analyzed = 0
            timestamp_origin = None
            timestamp = 0.0
            next_probe = 0.0
            display_geometry = None
            winners: dict[int, _Candidate] = {}
            for frame in container.decode(stream):
                decoded += 1
                if decoded > MAX_DECODED_FRAMES or time.monotonic() > deadline:
                    raise RuntimeError(
                        "Video processing exceeded its limit. Try a shorter clip."
                    )
                _frame_size(frame.width, frame.height)
                raw_time = frame.time
                if raw_time is not None and math.isfinite(raw_time):
                    if timestamp_origin is None:
                        timestamp_origin = raw_time - (decoded - 1) * period
                    elapsed = raw_time - timestamp_origin
                else:
                    elapsed = timestamp + period if decoded > 1 else 0.0
                if decoded > 1 and elapsed <= timestamp:
                    elapsed = timestamp + period
                timestamp = max(0.0, elapsed)
                if timestamp > MAX_DURATION_SECONDS:
                    raise RuntimeError(
                        f"Trim the video to {MAX_DURATION_SECONDS} seconds or less."
                    )
                rotation = int(frame.rotation) % 360
                geometry = (frame.width, frame.height, rotation)
                if rotation not in (0, 90, 180, 270) or (
                    display_geometry is not None and geometry != display_geometry
                ):
                    raise RuntimeError(
                        "Video size or orientation changes. Save it with a fixed orientation."
                    )
                display_geometry = geometry
                if timestamp + 1e-6 < next_probe:
                    continue
                analyzed += 1
                next_probe = timestamp + probe_interval
                bucket = math.floor(timestamp / bucket_width)
                signature = _frame_signature(frame, rotation)
                sharpness = _sharpness(signature)
                previous = winners.get(bucket)
                if previous is None and len(winners) >= MAX_CANDIDATES:
                    raise RuntimeError(
                        "Video timing is inconsistent. Export the clip with a fixed frame rate."
                    )
                if previous is not None and previous.sharpness >= sharpness:
                    continue
                candidate_path = Path(directory) / f"{bucket:06d}.jpg"
                width, height = _save_candidate(
                    frame, candidate_path, resolution, rotation
                )
                winners[bucket] = _Candidate(
                    VideoView(
                        candidate_path,
                        timestamp,
                        decoded - 1,
                        frame.width,
                        frame.height,
                        width,
                        height,
                        rotation,
                    ),
                    signature,
                    sharpness,
                )
            if not winners:
                raise RuntimeError("The video contains no readable frames.")

            frames = []
            for view in _select(list(winners.values()), limit):
                selected = destination / f"frame_{view.frame_index:06d}.jpg"
                os.replace(view.path, selected)
                frames.append(
                    VideoView(
                        selected,
                        view.timestamp_seconds,
                        view.frame_index,
                        view.encoded_width,
                        view.encoded_height,
                        view.width,
                        view.height,
                        view.rotation_degrees,
                    )
                )
            return VideoSample(
                tuple(frames), decoded, analyzed, max(timestamp, duration)
            )
    except (OSError, av.FFmpegError) as error:
        raise RuntimeError(
            f"Could not read video {path.name}. Try a local MP4 or MOV."
        ) from error
