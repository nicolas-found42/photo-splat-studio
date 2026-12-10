"""Turn one photo into camera-facing 3D Gaussians using local relative depth."""

from collections.abc import Callable
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageOps

from .paths import asset


_HFOV_DEGREES = 62.0
_NEAR_DEPTH = 1.5
_FAR_DEPTH = 6.0
_RASTER_LONG_EDGE = {"standard": 448, "high": 896}
_PATCH_SIZE = 14
_SH_DC = 0.28209479177387814
_RGB_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_RGB_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
_PLY_FIELDS = (
    "x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2",
    "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3",
)


def reconstruct(
    photos: list[Path],
    subject: str,
    quality: str,
    workdir: Path,
    progress: Callable[[str, float], None],
) -> dict:
    """Write a Gaussian PLY, source thumbnail, and assumed camera to a job directory."""
    if len(photos) != 1:
        raise ValueError("Choose one photo for a single-photo preview.")
    if subject not in {"auto", "room", "object"}:
        raise ValueError("Subject must be auto, object, or room.")
    if quality not in _RASTER_LONG_EDGE:
        raise ValueError("Choose Standard or High quality for this preview.")

    progress("Opening photo", 0.05)
    photo_path = photos[0]
    try:
        with Image.open(photo_path) as opened:
            photo = ImageOps.exif_transpose(opened).convert("RGB")
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError(f"Could not read {photo_path.name}. Choose a supported photo file.") from error

    model_path = asset("depth-dynamic.onnx")
    if not model_path.is_file():
        raise RuntimeError("The local depth model is missing. Reinstall Photo Splat Studio to restore it.")

    progress("Estimating depth", 0.20)
    depth, inference_size = _estimate_depth(photo, model_path)
    long_edge = _RASTER_LONG_EDGE[quality]
    raster_size = tuple(max(1, round(dimension * long_edge / max(photo.size))) for dimension in photo.size)
    width, height = raster_size
    depth = _resize_depth_axis(_resize_depth_axis(depth, width, axis=1), height, axis=0)
    color = photo.resize(raster_size, Image.Resampling.LANCZOS)
    quantiles = np.quantile(depth, [0.02, 0.98]) if np.isfinite(depth).all() else None
    if quantiles is None or quantiles[1] <= quantiles[0]:
        raise ValueError("The photo did not provide usable depth. Try a clear, well-lit photo with more visible detail.")
    nearer = np.clip((depth - quantiles[0]) / (quantiles[1] - quantiles[0]), 0, 1)
    distance = 1 / (1 / _FAR_DEPTH + nearer * (1 / _NEAR_DEPTH - 1 / _FAR_DEPTH))
    focal = width / (2 * math.tan(math.radians(_HFOV_DEGREES / 2)))

    progress("Writing Gaussian splats", 0.72)
    workdir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".preview-", dir=workdir) as temporary:
        staged = Path(temporary)
        _write_gaussian_ply(staged / "scene.ply", color, distance, focal)
        thumbnail = photo.copy()
        thumbnail.thumbnail((640, 640), Image.Resampling.LANCZOS)
        thumbnail.save(staged / "thumbnail.jpg", quality=88)
        # The PLY is in Blender camera-local axes. Swap Y and Z signs to get OpenCV coordinates.
        camera = {
            "version": 1,
            "width": width,
            "height": height,
            "fx": focal,
            "fy": focal,
            "cx": width / 2,
            "cy": height / 2,
            "world_to_camera": [[1, 0, 0, 0], [0, -1, 0, 0], [0, 0, -1, 0], [0, 0, 0, 1]],
            "convention": "OpenCV camera: +X right, +Y down, +Z forward; top-left pixel origin",
            "raster_size": [width, height],
            "source_size": list(photo.size),
            "inference_size": list(inference_size),
            "horizontal_fov_degrees": _HFOV_DEGREES,
            "camera_calibration": "assumed horizontal field of view with centered principal point",
            "distance_range": [_NEAR_DEPTH, _FAR_DEPTH],
            "distance_units": "arbitrary preview units",
            "suggested_lateral_movement": 0.06,
            "subject": subject,
        }
        (staged / "camera.json").write_text(json.dumps(camera, indent=2) + "\n", encoding="utf-8")
        for name in ("scene.ply", "thumbnail.jpg", "camera.json"):
            (staged / name).replace(workdir / name)
    progress("Preview ready", 1.0)

    warnings = [
        "This preview works best close to the original view. Larger camera moves can expose gaps.",
        "Depth is estimated from one photo. Distances use an arbitrary scale.",
    ]
    if subject == "object":
        warnings.append("The preview includes the background and the sides of the object visible in the photo.")
    return {"warnings": warnings}


def _estimate_depth(photo: Image.Image, model_path: Path) -> tuple[np.ndarray, tuple[int, int]]:
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    import onnxruntime as ort

    ort.disable_telemetry_events()

    scale = min(518 / min(photo.size), 1036 / max(photo.size))
    width, height = (
        max(_PATCH_SIZE, _PATCH_SIZE * round(dimension * scale / _PATCH_SIZE))
        for dimension in photo.size
    )
    rgb = np.asarray(photo.resize((width, height), Image.Resampling.BICUBIC), dtype=np.float32) / 255
    normalized = (rgb - _RGB_MEAN) / _RGB_STD
    tensor = np.ascontiguousarray(normalized.transpose(2, 0, 1)[None])

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
    (depth,) = session.run(["predicted_depth"], {"pixel_values": tensor})
    if depth.shape != (1, height, width):
        raise RuntimeError("The local depth model returned an unexpected image size.")
    return depth[0], (width, height)


def _resize_depth_axis(depth: np.ndarray, size: int, axis: int) -> np.ndarray:
    source = depth.shape[axis]
    if size == source:
        return depth
    centers = (np.arange(size) + 0.5) * source / size - 0.5
    taps = np.floor(centers).astype(np.int64)[:, None] + [-1, 0, 1, 2]
    x = np.abs(centers[:, None] - taps)
    # Match the checkpoint's half-pixel bicubic depth postprocessing.
    a = -0.75
    inside = ((a + 2) * x - (a + 3)) * x**2 + 1
    outside = ((a * x - 5 * a) * x + 8 * a) * x - 4 * a
    weights = np.where(x <= 1, inside, np.where(x < 2, outside, 0)).astype(np.float32)
    samples = np.take(np.moveaxis(depth, axis, -1), np.clip(taps, 0, source - 1), axis=-1)
    return np.moveaxis((samples * weights).sum(axis=-1), -1, axis)


def _write_gaussian_ply(path: Path, color: Image.Image, distance: np.ndarray, focal: float) -> None:
    height, width = distance.shape
    pixel_x = np.arange(width, dtype=np.float32) + 0.5 - width / 2
    pixel_y = height / 2 - (np.arange(height, dtype=np.float32) + 0.5)
    unit_per_pixel = distance / focal
    dc = (np.asarray(color, dtype=np.float32) / 255 - 0.5) / _SH_DC

    # Standard 3DGS PLY stores log scales, logit opacity, and a wxyz quaternion.
    # Camera-aligned anisotropic splats are wide across the image and thin in depth.
    records = np.zeros((height, width, len(_PLY_FIELDS)), dtype="<f4")
    records[:, :, 0] = pixel_x * unit_per_pixel
    records[:, :, 1] = pixel_y[:, None] * unit_per_pixel
    records[:, :, 2] = -distance
    records[:, :, 6:9] = dc
    records[:, :, 9] = math.log(0.85 / 0.15)
    records[:, :, 10:12] = np.log(0.62 * unit_per_pixel)[:, :, None]
    records[:, :, 12] = np.log(0.14 * unit_per_pixel)
    records[:, :, 13] = 1

    header = [
        "ply", "format binary_little_endian 1.0", f"element vertex {width * height}",
        *(f"property float {name}" for name in _PLY_FIELDS), "end_header", "",
    ]
    with path.open("wb") as stream:
        stream.write("\n".join(header).encode("ascii"))
        records.tofile(stream)
