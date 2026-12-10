"""Static multi-photo reconstruction through CPU COLMAP and native Brush."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

import numpy as np
import pycolmap
from PIL import Image, ImageOps

from .paths import asset


@dataclass(frozen=True)
class TrainingPreset:
    resolution: int
    steps: int
    max_splats: int


PRESETS = {
    "standard": TrainingPreset(resolution=1024, steps=4_000, max_splats=350_000),
    "high": TrainingPreset(resolution=1600, steps=12_000, max_splats=1_000_000),
}

# Retain the established minimum for captures with three or more input photos.
MIN_VIEWS = 3
PAIR_VIEWS = 2
MIN_POINTS = 30
NO_DEPTH_ERROR = (
    "The matched photos provide too little 3D depth to reconstruct this capture. "
    "Capture new overlapping views while moving the camera around the subject."
)
BRUSH_ITERATION = re.compile(rb"\bRefine iter (\d+),")
SH_REST_PROPERTIES = tuple(
    {f"f_rest_{index}" for index in range(count)} for count in (9, 24, 45)
)
GEOMETRIC_PAIR_CONFIGS = frozenset(
    int(config)
    for config in (
        pycolmap.TwoViewGeometryConfiguration.CALIBRATED,
        pycolmap.TwoViewGeometryConfiguration.CALIBRATED_RIG,
        pycolmap.TwoViewGeometryConfiguration.UNCALIBRATED,
    )
)
SPLAT_PROPERTIES = frozenset(
    [
        "x",
        "y",
        "z",
        "opacity",
        *(f"f_dc_{index}" for index in range(3)),
        *(f"scale_{index}" for index in range(3)),
        *(f"rot_{index}" for index in range(4)),
    ]
)


def _stage_photos(
    photos: list[Path], staged_dir: Path
) -> tuple[dict[str, Path], list[str]]:
    staged: dict[str, Path] = {}
    duplicates: list[str] = []
    seen: set[bytes] = set()

    for photo in photos:
        try:
            with Image.open(photo) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
                pixels = hashlib.sha256(image.tobytes())
                pixels.update(f"{image.width}x{image.height}".encode("ascii"))
                digest = pixels.digest()
                if digest in seen:
                    duplicates.append(photo.name)
                    continue

                name = f"view_{len(staged):05d}.jpg"
                tags = image.getexif()
                # Normalize the codec and orientation while retaining optical
                # metadata when available.
                save_args = {"exif": tags.tobytes()} if tags else {}
                image.save(
                    staged_dir / name, "JPEG", quality=96, subsampling=0, **save_args
                )
                staged[name] = photo
                seen.add(digest)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise RuntimeError(f"Unable to read photo {photo.name}: {error}") from error

    return staged, duplicates


def _seed_depth_ratio(model: pycolmap.Reconstruction) -> float:
    # Sample at most 4096 points and downweight the influence of isolated floaters
    # before estimating how nearly planar the reconstruction is.
    stride = max(1, math.ceil(model.num_points3D() / 4096))
    xyz = np.asarray(
        [point.xyz for point in islice(model.points3D.values(), 0, None, stride)]
    )
    xyz = xyz[np.isfinite(xyz).all(axis=1)]
    if len(xyz) < MIN_POINTS:
        return 0.0
    center = np.median(xyz, axis=0)
    distance = np.linalg.norm(xyz - center, axis=1)
    trimmed = xyz[distance <= np.quantile(distance, 0.90)]
    singular_values = np.linalg.svd(
        trimmed - np.median(trimmed, axis=0), compute_uv=False
    )
    return (
        float(singular_values[-1] / singular_values[0]) if singular_values[0] else 0.0
    )


def _geometric_pairs(database: Path) -> list[tuple[int, int]]:
    # Only pair IDs and configuration are needed. Reading the entire collection of
    # inlier correspondences would duplicate a substantial part of the database.
    with closing(sqlite3.connect(database)) as connection:
        return [
            pycolmap.pair_id_to_image_pair(pair_id)
            for pair_id, config in connection.execute(
                "SELECT pair_id, config FROM two_view_geometries WHERE rows > 0"
            )
            if config in GEOMETRIC_PAIR_CONFIGS
        ]


def _choose_component(
    models: dict[int, pycolmap.Reconstruction],
    pairs: list[tuple[int, int]],
    minimum_views: int = MIN_VIEWS,
) -> tuple[int, pycolmap.Reconstruction, int, float]:
    candidates = sorted(
        models.items(),
        key=lambda entry: (
            -entry[1].num_reg_images(),
            -entry[1].num_points3D(),
            entry[0],
        ),
    )
    degenerate = False
    for model_id, model in candidates:
        if model.num_reg_images() < minimum_views or model.num_points3D() < MIN_POINTS:
            continue
        if not math.isfinite(model.compute_mean_reprojection_error()):
            continue
        registered_ids = set(model.reg_image_ids())
        supported_pairs = sum(
            a in registered_ids and b in registered_ids for a, b in pairs
        )
        depth_ratio = _seed_depth_ratio(model)
        # Crops of a single perspective can yield many points with low residual
        # and misleading depth estimates. Require parallax evidence from matches.
        if supported_pairs == 0 or (
            depth_ratio < 0.01 and supported_pairs < MIN_VIEWS - 1
        ):
            degenerate = True
            continue
        return model_id, model, supported_pairs, depth_ratio

    if degenerate or minimum_views == PAIR_VIEWS:
        raise RuntimeError(NO_DEPTH_ERROR)
    raise RuntimeError(
        "The photos could not be registered into one coherent 3D view set. "
        "Use at least three distinct, overlapping views with visible texture and camera movement."
    )


def _mapping_options(
    threads: int, two_view: bool
) -> pycolmap.IncrementalPipelineOptions:
    options = pycolmap.IncrementalPipelineOptions(num_threads=threads, random_seed=42)
    if two_view:
        # The default triangulator ignores tracks with only two observations.
        # Keep them here after the initial match and parallax checks.
        options.min_model_size = PAIR_VIEWS
        options.multiple_models = False
        options.structure_less_registration_fallback = False
        options.init_num_trials = 8
        options.mapper.init_min_num_inliers = 50
        options.mapper.init_min_tri_angle = 4.0
        options.triangulation.ignore_two_view_tracks = False
    return options


def _validate_export(path: Path) -> tuple[int, str]:
    """Check the exact float32 Gaussian PLY format emitted by the pinned Brush."""
    try:
        with path.open("rb") as stream:
            if stream.readline(256).strip() != b"ply":
                raise ValueError("missing PLY signature")
            if stream.readline(256).strip() != b"format binary_little_endian 1.0":
                raise ValueError("expected binary little-endian encoding")

            vertex_count = 0
            properties: list[str] = []
            axis = ""
            while True:
                line = stream.readline(1024)
                if not line or len(line) >= 1024 or stream.tell() > 32_768:
                    raise ValueError("invalid PLY header")
                words = line.decode("ascii").split()
                if words == ["end_header"]:
                    break
                if words[:2] == ["element", "vertex"] and len(words) == 3:
                    vertex_count = int(words[2])
                elif words[:1] == ["element"]:
                    raise ValueError("unexpected PLY element")
                elif words[:2] == ["property", "float"] and len(words) == 3:
                    properties.append(words[2])
                elif words[:1] == ["property"]:
                    raise ValueError("unexpected PLY property")
                elif words[:3] == ["comment", "Vertical", "axis:"] and len(words) == 4:
                    axis = words[3].lower()

            if vertex_count <= 0 or not SPLAT_PROPERTIES.issubset(properties):
                raise ValueError("missing Gaussian splat geometry or attributes")
            if len(properties) != len(set(properties)):
                raise ValueError("duplicate PLY properties")
            sh = {name for name in properties if name.startswith("f_rest_")}
            if sh and sh not in SH_REST_PROPERTIES:
                raise ValueError("incomplete spherical harmonics properties")
            if path.stat().st_size - stream.tell() != 4 * vertex_count * len(
                properties
            ):
                raise ValueError("PLY payload size does not match its header")

            while chunk := stream.read(1024 * 1024):
                if not np.isfinite(np.frombuffer(chunk, dtype="<f4")).all():
                    raise ValueError("non-finite Gaussian splat parameters")
            return vertex_count, axis or "y"
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"Brush did not produce a valid Gaussian PLY: {error}"
        ) from error


def _launch_brush(command: list[str], run: Path) -> subprocess.Popen:
    env = {**os.environ, "RUST_LOG": "info"}
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root and sys.platform.startswith("linux"):
        old_path = env.get("LD_LIBRARY_PATH_ORIG")
        if old_path is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = old_path

    if frozen_root and (sys.platform == "darwin" or os.name == "nt"):
        path_name = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "PATH"
        if path_name in env:
            root = Path(frozen_root).resolve()
            paths = env[path_name].split(os.pathsep)
            kept = [
                entry
                for entry in paths
                if not entry or not Path(entry).resolve().is_relative_to(root)
            ]
            if kept:
                env[path_name] = os.pathsep.join(kept)
            else:
                env.pop(path_name)

    settings = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "cwd": run,
        "env": env,
        "creationflags": subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    }
    if os.name != "nt" or not frozen_root:
        return subprocess.Popen(command, **settings)

    # The Windows bootloader alters the DLL search directory at process level.
    # Launch the external engine with the default search and restore ours
    # immediately afterward for subsequent imports in this worker.
    import ctypes

    set_directory = ctypes.windll.kernel32.SetDllDirectoryW
    set_directory.argtypes = [ctypes.c_wchar_p]
    if not set_directory(None):
        raise OSError("Could not restore the system DLL search path for Brush.")
    try:
        return subprocess.Popen(command, **settings)
    finally:
        set_directory(str(frozen_root))


def _train(
    executable: Path,
    posed: Path,
    run: Path,
    preset: TrainingPreset,
    log_path: Path,
    progress: Callable[[str, float], None],
) -> Path:
    folder = run / "result"
    folder.mkdir()
    command = [
        str(executable),
        str(posed),
        "--total-steps",
        str(preset.steps),
        "--max-resolution",
        str(preset.resolution),
        "--max-splats",
        str(preset.max_splats),
        "--export-every",
        str(preset.steps),
        "--export-path",
        str(folder),
        "--export-name",
        "scene.ply",
    ]
    # Brush inherits the worker's process group so an app cancellation stops
    # both processes. Also stop the child for an interrupt handled here.
    with log_path.open("wb", buffering=0) as log, _launch_brush(command, run) as brush:
        assert brush.stdout is not None
        try:
            for line in brush.stdout:
                log.write(line)
                if match := BRUSH_ITERATION.search(line):
                    fraction = min(1.0, int(match[1]) / preset.steps)
                    progress("Training Gaussian splat", 0.42 + 0.51 * fraction)
            code = brush.wait()
        except BaseException:
            brush.terminate()
            try:
                brush.wait(timeout=5)
            except subprocess.TimeoutExpired:
                brush.kill()
            raise
    if code != 0:
        with log_path.open("rb") as log:
            log.seek(max(0, log_path.stat().st_size - 6000))
            tail = log.read().decode("utf-8", errors="replace")
        if any(
            phrase in tail.lower()
            for phrase in ("no possible adapter", "failed to find", "no adapter")
        ):
            raise RuntimeError(
                "Brush could not find a compatible GPU adapter. See brush.log."
            )
        if "min > max" in tail and "Starting from colmap points" in tail:
            raise RuntimeError(
                "The sparse reconstruction is too small or degenerate for Brush training. "
                "Capture wider, overlapping viewpoints. See brush.log."
            )
        raise RuntimeError(f"Brush training failed (exit code {code}). See brush.log.")
    return folder / "scene.ply"


def _camera_metadata(
    posed_model: pycolmap.Reconstruction,
    image_name: str,
    original_name: str,
    world_from_colmap: pycolmap.Sim3d,
) -> dict:
    image = posed_model.find_image_with_name(image_name)
    if image is None or not image.has_pose:
        raise RuntimeError(
            "The undistorted camera for the thumbnail could not be recovered."
        )
    camera = posed_model.camera(image.camera_id)
    matrix = image.cam_from_world().matrix()
    intrinsics = (
        camera.focal_length_x,
        camera.focal_length_y,
        camera.principal_point_x,
        camera.principal_point_y,
    )
    if (
        not np.isfinite(matrix).all()
        or not np.isfinite(intrinsics).all()
        or min(intrinsics[:2]) <= 0
        or min(camera.width, camera.height) <= 0
    ):
        raise RuntimeError("The reconstructed camera has invalid calibration.")
    # Brush initializes directly from the COLMAP sparse positions and keeps
    # that world frame in its PLY export. Camera fields below are OpenCV w2c.
    return {
        "version": 1,
        "width": camera.width,
        "height": camera.height,
        "fx": intrinsics[0],
        "fy": intrinsics[1],
        "cx": intrinsics[2],
        "cy": intrinsics[3],
        "world_to_camera": matrix.tolist(),
        "camera_convention": "OpenCV: +X right, +Y down, +Z forward",
        "camera_calibration": "undistorted COLMAP intrinsics and pose",
        "distance_units": "normalized reconstruction units, without physical scale",
        "world_from_colmap": world_from_colmap.matrix().tolist(),
        "source_filename": original_name,
    }


def reconstruct(
    photos: list[Path],
    subject: str,
    quality: str,
    workdir: Path,
    progress: Callable[[str, float], None],
) -> dict:
    """Register independent viewpoints and publish a trained Gaussian scene."""
    if subject not in {"object", "room"}:
        raise ValueError(f"Unknown subject: {subject}")
    if quality not in PRESETS:
        raise ValueError(f"Unknown reconstruction quality: {quality}")
    if len(photos) < PAIR_VIEWS:
        raise RuntimeError("Select at least two distinct views for reconstruction.")

    two_view = len(photos) == PAIR_VIEWS
    minimum_views = PAIR_VIEWS if two_view else MIN_VIEWS
    preset = PRESETS[quality]
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    threads = min(8, os.cpu_count() or 1)
    warnings: list[str] = []
    with tempfile.TemporaryDirectory(prefix=".multiview-", dir=workdir) as staging:
        run = Path(staging)
        image_dir = run / "images"
        image_dir.mkdir()
        progress("Preparing photos", 0.0)
        staged, duplicates = _stage_photos(photos, image_dir)
        if len(staged) < minimum_views:
            if two_view:
                raise RuntimeError(
                    "These photos show the same view. Take two overlapping photos from different positions."
                )
            raise RuntimeError(
                "Multi-photo reconstruction requires at least three distinct views."
            )
        if duplicates:
            warnings.append(f"Skipped {len(duplicates)} duplicate input photo(s).")
        if two_view:
            warnings.append(
                "Two-photo reconstruction covers a limited range of views and has no physical scale. "
                "Add more overlapping photos from different positions for better coverage."
            )
        progress("Preparing photos", 0.08)

        executable = Path(asset("brush.exe" if os.name == "nt" else "brush")).resolve()
        if not executable.is_file():
            raise RuntimeError(
                "The installed Brush training engine could not be found."
            )

        database = run / "registration.db"
        sparse = run / "sparse"
        sparse.mkdir()
        progress("Registering cameras", 0.08)
        pycolmap.extract_features(
            database,
            image_dir,
            camera_mode=pycolmap.CameraMode.AUTO,
            extraction_options=pycolmap.FeatureExtractionOptions(
                max_image_size=max(1600, preset.resolution), num_threads=threads
            ),
            device=pycolmap.Device.cpu,
        )
        progress("Registering cameras", 0.20)
        pycolmap.match_exhaustive(
            database,
            matching_options=pycolmap.FeatureMatchingOptions(num_threads=threads),
            device=pycolmap.Device.cpu,
        )
        pairs = _geometric_pairs(database)
        if not pairs:
            with pycolmap.Database.open(database) as registration:
                if registration.num_verified_image_pairs() > 0:
                    raise RuntimeError(NO_DEPTH_ERROR)
            raise RuntimeError(
                "No overlapping views could be matched. Use distinct, overlapping photos with visible texture."
            )
        progress("Registering cameras", 0.32)
        models = pycolmap.incremental_mapping(
            database,
            image_dir,
            sparse,
            options=_mapping_options(threads, two_view),
        )
        if not models:
            if two_view:
                raise RuntimeError(NO_DEPTH_ERROR)
            raise RuntimeError(
                "No coherent camera reconstruction was found. "
                "Capture overlapping photos while moving the camera around the subject."
            )

        model_id, model, supported_pairs, depth_ratio = _choose_component(
            models, pairs, minimum_views
        )
        registered = [model.image(image_id) for image_id in model.reg_image_ids()]
        selected_names = {image.name for image in registered}
        missed = [
            source.name for name, source in staged.items() if name not in selected_names
        ]
        if missed:
            warnings.append(
                f"Registered {len(registered)} of {len(staged)} distinct photos. "
                "The result covers only the connected views."
            )
        if len(registered) * 2 < len(staged):
            warnings.append(
                "Most photos did not join the chosen reconstruction. "
                "Capture more overlapping viewpoints for wider coverage."
            )
        if len(models) > 1:
            warnings.append(
                f"COLMAP found {len(models)} components. The strongest usable component was trained."
            )

        # Sparse SfM scale is arbitrary, but Brush uses fixed numerical bounds
        # in its seed initialization. Normalize points and cameras together.
        normalized_from_colmap = model.normalize(extent=10.0, use_images=False)
        normalization_scale = float(np.asarray(normalized_from_colmap.scale).item())
        if (
            not np.isfinite(normalized_from_colmap.matrix()).all()
            or normalization_scale <= 0
        ):
            raise RuntimeError(
                "The registered geometry could not be scaled for training."
            )
        selected_model = sparse / str(model_id)
        model.write(selected_model)
        posed = run / "posed"
        pycolmap.undistort_images(
            posed,
            selected_model,
            image_dir,
            undistort_options=pycolmap.UndistortCameraOptions(
                max_image_size=preset.resolution
            ),
            jpeg_quality=96,
            num_threads=threads,
        )
        progress("Registering cameras", 0.42)

        progress("Training Gaussian splat", 0.42)
        export = _train(executable, posed, run, preset, workdir / "brush.log", progress)
        progress("Training Gaussian splat", 0.93)

        progress("Exporting scene", 0.94)
        gaussians, axis = _validate_export(export)
        thumbnail_source = max(
            registered, key=lambda image: (image.num_points3D, image.name)
        )
        thumbnail = run / "thumbnail.jpg"
        with Image.open(posed / "images" / thumbnail_source.name) as source:
            image = source.convert("RGB")
            image.thumbnail((480, 480), Image.Resampling.LANCZOS)
            image.save(thumbnail, "JPEG", quality=89)
        posed_model = pycolmap.Reconstruction(posed / "sparse")
        camera = _camera_metadata(
            posed_model,
            thumbnail_source.name,
            staged[thumbnail_source.name].name,
            normalized_from_colmap,
        )
        camera_file = run / "camera.json"
        camera_file.write_text(
            json.dumps(camera, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        os.replace(thumbnail, workdir / "thumbnail.jpg")
        os.replace(camera_file, workdir / "camera.json")
        os.replace(export, workdir / "scene.ply")
        progress("Exporting scene", 1.0)

        return {
            "warnings": warnings,
            "input_photos": len(photos),
            "unique_photos": len(staged),
            "registered_photos": len(registered),
            "registered_filenames": [
                source.name for name, source in staged.items() if name in selected_names
            ],
            "unregistered_filenames": missed,
            "duplicate_filenames": duplicates,
            "components": len(models),
            "sparse_points": model.num_points3D(),
            "mean_reprojection_error_px": model.compute_mean_reprojection_error(),
            "geometric_pairs": supported_pairs,
            "seed_depth_ratio": depth_ratio,
            "normalization_scale": normalization_scale,
            "gaussians": gaussians,
            "training_steps": preset.steps,
            "axis_up": axis,
            "thumbnail_source": {
                "type": "input_photo",
                "filename": staged[thumbnail_source.name].name,
            },
        }
