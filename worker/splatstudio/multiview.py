"""Static multi-photo reconstruction through CPU COLMAP and native Brush."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from itertools import islice, pairwise
from pathlib import Path

import numpy as np
import pycolmap
from PIL import Image, ImageOps

from . import video
from .paths import asset


@dataclass(frozen=True)
class TrainingPreset:
    resolution: int
    steps: int
    max_splats: int
    dense_refinement: bool = False


PRESETS = {
    "standard": TrainingPreset(resolution=1024, steps=4_000, max_splats=350_000),
    "high": TrainingPreset(resolution=1600, steps=12_000, max_splats=1_000_000),
}

MIN_VIEWS = 3
PAIR_VIEWS = 2
# The measured well-covered bowl registered 40 cameras. Keep the baseline
# growth rate for sparse captures, where additional splits can amplify errors.
DENSE_REFINEMENT_MIN_VIEWS = 40
VIDEO_FRAME_BUDGET = {"standard": 48, "high": 80}
DENSE_VIDEO_FRAME_BUDGET = 80
MIN_POINTS = 30
NO_DEPTH_ERROR = (
    "The matched views provide too little 3D depth to reconstruct this capture. "
    "Capture overlapping views of the same static scene from different camera positions."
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


@dataclass(frozen=True)
class _ViewSource:
    path: Path
    frame: video.VideoView | None = None
    clip_index: int | None = None

    @property
    def label(self) -> str:
        if self.frame is None:
            return self.path.name
        return f"{self.path.name} at {self.frame.timestamp_seconds:.3f} s"


def _stage_video_views(
    clips: list[Path],
    images: Path,
    staged: dict[str, _ViewSource],
    workdir: Path,
    quality: str,
    progress: Callable[[str, float], None],
    *,
    frame_budget: int | None = None,
    clip_indices: list[int] | None = None,
) -> dict:
    if len(clips) > video.MAX_CLIPS:
        raise RuntimeError(
            f"Select up to {video.MAX_CLIPS} video clips per reconstruction."
        )
    signatures = []
    for name in staged:
        with Image.open(images / name) as image:
            signatures.append(video.image_signature(image))
    budget, remainder = divmod(frame_budget or VIDEO_FRAME_BUDGET[quality], len(clips))
    metadata = []
    total = 0
    sample_size = max(1600, PRESETS[quality].resolution)
    progress("Sampling video frames", 0.04)
    for index, clip in enumerate(clips):
        clip_index = index if clip_indices is None else clip_indices[index]
        with tempfile.TemporaryDirectory(prefix="clip-", dir=images.parent) as folder:
            sample = video.sample_video(
                clip,
                Path(folder),
                limit=budget + (index < remainder),
                resolution=sample_size,
            )
            kept = []
            for frame in sample.frames:
                with Image.open(frame.path) as image:
                    signature = video.image_signature(image)
                if any(video.same_view(signature, prior) for prior in signatures):
                    continue
                name = f"view_{len(staged):05d}.jpg"
                os.replace(frame.path, images / name)
                signatures.append(signature)
                staged[name] = _ViewSource(clip, frame, clip_index)
                record = asdict(frame)
                del record["path"]
                kept.append(record)
            total += len(kept)
            metadata.append(
                {
                    "filename": clip.name,
                    "clip_index": clip_index,
                    "duration_seconds": sample.duration_seconds,
                    "decoded_frames": sample.decoded_frames,
                    "analyzed_frames": sample.analyzed_frames,
                    "selected_frames": len(kept),
                    "frames": kept,
                }
            )
        progress("Sampling video frames", 0.04 + 0.04 * (index + 1) / len(clips))
    receipt = {"frame_count": total, "videos": metadata}
    _write_receipt(workdir / "video-sampling.json", receipt)
    return receipt


def _write_receipt(path: Path, receipt: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(receipt, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _extract_features(
    database: Path,
    images: Path,
    staged: dict[str, _ViewSource],
    resolution: int,
    threads: int,
) -> None:
    options = pycolmap.FeatureExtractionOptions(
        max_image_size=max(1600, resolution), num_threads=threads
    )
    clip_groups: dict[int, list[str]] = {}
    stills = []
    for name, source in staged.items():
        if source.clip_index is None:
            stills.append(name)
        else:
            clip_groups.setdefault(source.clip_index, []).append(name)
    if stills:
        pycolmap.extract_features(
            database,
            images,
            image_names=stills,
            camera_mode=pycolmap.CameraMode.AUTO,
            extraction_options=options,
            device=pycolmap.Device.cpu,
        )
    # Every frame within a clip has the same image dimensions and belongs to
    # one lens. Different clips and original stills keep separate calibration.
    for names in clip_groups.values():
        pycolmap.extract_features(
            database,
            images,
            image_names=names,
            camera_mode=pycolmap.CameraMode.SINGLE,
            extraction_options=options,
            device=pycolmap.Device.cpu,
        )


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


@dataclass(frozen=True)
class _Registration:
    image_dir: Path
    staged: dict[str, _ViewSource]
    model_path: Path
    model: pycolmap.Reconstruction
    geometric_pairs: int
    depth_ratio: float
    components: int
    registered: tuple[pycolmap.Image, ...]
    names: frozenset[str]


def _register(
    image_dir: Path,
    staged: dict[str, _ViewSource],
    has_clips: bool,
    preset: TrainingPreset,
    threads: int,
    two_view: bool,
    progress: Callable[[str, float], None],
) -> _Registration:
    database = image_dir.parent / "registration.db"
    progress("Registering cameras", 0.08)
    if has_clips:
        _extract_features(database, image_dir, staged, preset.resolution, threads)
    else:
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
            "No overlapping views could be matched. Capture distinct, overlapping views of the same scene with visible texture."
        )
    progress("Registering cameras", 0.32)
    # A still capture can contain a valid overlapping pair alongside other
    # photos. Reuse verified matches and apply the established two-view gate.
    attempts = (two_view,) if has_clips or two_view else (False, True)
    first_error = None
    for index, pair_mode in enumerate(attempts):
        if index:
            progress("Checking smaller connected view sets", 0.34)
        sparse = image_dir.parent / ("sparse-pair" if index else "sparse")
        sparse.mkdir()
        minimum_views = PAIR_VIEWS if pair_mode else MIN_VIEWS
        models = pycolmap.incremental_mapping(
            database,
            image_dir,
            sparse,
            options=_mapping_options(threads, pair_mode),
        )
        try:
            if not models:
                if pair_mode:
                    raise RuntimeError(NO_DEPTH_ERROR)
                raise RuntimeError(
                    "No coherent camera reconstruction was found. "
                    "Capture the same static scene from more overlapping camera positions."
                )
            model_id, model, supported_pairs, depth_ratio = _choose_component(
                models, pairs, minimum_views
            )
        except RuntimeError as error:
            if first_error is None:
                first_error = error
            continue
        registered = tuple(model.image(image_id) for image_id in model.reg_image_ids())
        return _Registration(
            image_dir,
            staged,
            sparse / str(model_id),
            model,
            supported_pairs,
            depth_ratio,
            len(models),
            registered,
            frozenset(image.name for image in registered),
        )
    assert first_error is not None
    raise first_error


@dataclass(frozen=True)
class _ClipCoverage:
    sampled: int
    registered: int
    span_seconds: float
    largest_gap_seconds: float

    @property
    def fraction(self) -> float:
        return self.registered / self.sampled if self.sampled else 0.0

    @property
    def fragmented(self) -> bool:
        # Ignore sparse/short samples and normal gaps between adjacent frames.
        return (
            self.sampled >= 8
            and self.fraction < 0.80
            and self.largest_gap_seconds >= max(3.0, self.span_seconds * 0.18)
        )


def _clip_coverage(registration: _Registration, clip_count: int) -> list[_ClipCoverage]:
    sampled: list[list[float]] = [[] for _ in range(clip_count)]
    registered: list[list[float]] = [[] for _ in range(clip_count)]
    for name, source in registration.staged.items():
        if source.frame is not None and source.clip_index is not None:
            seconds = source.frame.timestamp_seconds
            sampled[source.clip_index].append(seconds)
            if name in registration.names:
                registered[source.clip_index].append(seconds)

    coverage = []
    for timestamps, fits in zip(sampled, registered, strict=True):
        if not timestamps:
            coverage.append(_ClipCoverage(0, 0, 0.0, 0.0))
            continue
        start, end = min(timestamps), max(timestamps)
        checkpoints = [start, *sorted(fits), end]
        gap = max(right - left for left, right in pairwise(checkpoints))
        coverage.append(_ClipCoverage(len(timestamps), len(fits), end - start, gap))
    return coverage


def _prefer_dense_coverage(
    first: list[_ClipCoverage], dense: list[_ClipCoverage]
) -> bool:
    improved = False
    for initial, retry in zip(first, dense, strict=True):
        if initial.registered and (
            not retry.registered
            or retry.fraction < initial.fraction - 0.10
            or retry.largest_gap_seconds
            > initial.largest_gap_seconds + max(0.75, initial.span_seconds * 0.08)
        ):
            return False
        if initial.fragmented and (
            initial.largest_gap_seconds - retry.largest_gap_seconds
            >= max(0.75, initial.largest_gap_seconds * 0.15)
            and retry.registered >= initial.registered
        ):
            improved = True
    return improved


def _recover_video_coverage(
    first: _Registration,
    receipt: dict,
    clips: list[Path],
    workdir: Path,
    threads: int,
    progress: Callable[[str, float], None],
) -> tuple[_Registration, dict, str | None]:
    initial_coverage = _clip_coverage(first, len(clips))
    fragmented = [
        index for index, clip in enumerate(initial_coverage) if clip.fragmented
    ]
    if not fragmented:
        return first, receipt, None

    initial_receipt = {
        **receipt,
        "coverage": [asdict(clip) for clip in initial_coverage],
    }
    _write_receipt(workdir / "video-sampling-first.json", initial_receipt)
    state = {"attempted": True, "selected_attempt": "initial"}
    chosen, selected_receipt = first, initial_receipt
    dense_directory = first.image_dir.parent / "dense"
    dense_images = dense_directory / "images"
    dense_staged = {}
    first_stills = {name for name in first.names if first.staged[name].frame is None}
    retained_clips = [
        entry for entry in receipt["videos"] if entry["clip_index"] not in fragmented
    ]
    retained_count = sum(entry["selected_frames"] for entry in retained_clips)

    def retry_progress(_stage: str, fraction: float) -> None:
        progress("Improving video coverage", 0.32 + min(fraction, 0.32) * 0.25)

    retry_progress("", 0.0)
    try:
        # Keep unchanged clips and stills byte-for-byte, and spend the
        # remaining frame budget on the fragmented clips only.
        dense_images.mkdir(parents=True)
        for name, source in first.staged.items():
            if source.clip_index in fragmented:
                continue
            staged_name = (
                name if source.frame is None else f"view_{len(dense_staged):05d}.jpg"
            )
            shutil.copyfile(first.image_dir / name, dense_images / staged_name)
            dense_staged[staged_name] = source
        dense_receipt = _stage_video_views(
            [clips[index] for index in fragmented],
            dense_images,
            dense_staged,
            dense_directory,
            "standard",
            retry_progress,
            frame_budget=DENSE_VIDEO_FRAME_BUDGET - retained_count,
            clip_indices=fragmented,
        )
        dense_receipt["videos"] = sorted(
            [*retained_clips, *dense_receipt["videos"]],
            key=lambda entry: entry["clip_index"],
        )
        dense_receipt["frame_count"] += retained_count
        _write_receipt(workdir / "video-sampling-retry.json", dense_receipt)
        dense = _register(
            dense_images,
            dense_staged,
            True,
            PRESETS["standard"],
            threads,
            len(dense_staged) == PAIR_VIEWS,
            retry_progress,
        )
        dense_coverage = _clip_coverage(dense, len(clips))
        dense_receipt["coverage"] = [asdict(clip) for clip in dense_coverage]
        _write_receipt(workdir / "video-sampling-retry.json", dense_receipt)
        if first_stills <= dense.names and _prefer_dense_coverage(
            initial_coverage, dense_coverage
        ):
            chosen, selected_receipt = dense, dense_receipt
            state["selected_attempt"] = "dense"
    except (RuntimeError, OSError, ValueError):
        # Sampling or pose failure must not discard an already usable map.
        state["retry_failed"] = True

    selected_receipt = {**selected_receipt, "coverage_recovery": state}
    _write_receipt(workdir / "video-sampling.json", selected_receipt)
    warning = (
        "Sampled more video frames and recovered additional camera coverage."
        if chosen is not first
        else "Additional video sampling did not improve coverage. Kept the first connected reconstruction."
    )
    return chosen, selected_receipt, warning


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
    if preset.dense_refinement:
        command.extend(("--growth-select-fraction", "0.12"))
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
    if subject not in {"auto", "object", "room"}:
        raise ValueError(f"Unknown subject: {subject}")
    if quality not in PRESETS:
        raise ValueError(f"Unknown reconstruction quality: {quality}")
    clips = [path for path in photos if video.is_video(path)]
    stills = [path for path in photos if not video.is_video(path)]
    if not clips and len(stills) < PAIR_VIEWS:
        raise RuntimeError("Select at least two distinct views for reconstruction.")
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
        staged_stills, duplicates = _stage_photos(stills, image_dir)
        staged = {name: _ViewSource(path) for name, path in staged_stills.items()}
        video_receipt = {}
        if clips:
            video_receipt = _stage_video_views(
                clips, image_dir, staged, workdir, quality, progress
            )
            if len(staged) < PAIR_VIEWS:
                raise RuntimeError(
                    "The video has too few distinct views. Record the same static scene from different, overlapping positions."
                )
        two_view = len(staged) == PAIR_VIEWS
        if len(staged) < PAIR_VIEWS:
            if len(stills) == PAIR_VIEWS:
                raise RuntimeError(
                    "These photos show the same view. Take two overlapping photos from different positions."
                )
            raise RuntimeError(
                "Multi-photo reconstruction requires at least two distinct views."
            )
        if duplicates:
            warnings.append(f"Skipped {len(duplicates)} duplicate input photo(s).")
        progress("Preparing photos", 0.08)

        executable = Path(asset("brush.exe" if os.name == "nt" else "brush")).resolve()
        if not executable.is_file():
            raise RuntimeError(
                "The installed Brush training engine could not be found."
            )

        registration = _register(
            image_dir, staged, bool(clips), preset, threads, two_view, progress
        )
        if clips:
            if quality == "standard":
                registration, video_receipt, recovery_warning = _recover_video_coverage(
                    registration, video_receipt, clips, workdir, threads, progress
                )
                if recovery_warning:
                    warnings.append(recovery_warning)
            for clip in video_receipt["videos"]:
                if not clip["selected_frames"]:
                    warnings.append(
                        f"No new viewpoints were selected from {clip['filename']}."
                    )
        staged = registration.staged
        image_dir = registration.image_dir
        model = registration.model
        registered = registration.registered
        selected_names = registration.names
        if len(registered) == PAIR_VIEWS:
            warnings.append(
                "Two-view reconstruction has limited coverage and no physical scale. "
                "Add overlapping views from more camera positions for better coverage."
            )
        missed = [
            source.label
            for name, source in staged.items()
            if name not in selected_names
        ]
        if missed:
            view_type = "views" if clips else "photos"
            warnings.append(
                f"Registered {len(registered)} of {len(staged)} distinct {view_type}. "
                "The result covers only the connected views."
            )
        if len(registered) * 2 < len(staged):
            warnings.append(
                "Most views did not join the chosen reconstruction. "
                "Capture more overlapping viewpoints for wider coverage."
            )
        if registration.components > 1:
            warnings.append(
                f"COLMAP found {registration.components} components. The strongest usable component was trained."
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
        selected_model = registration.model_path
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

        if (
            not clips
            and quality == "standard"
            and len(registered) >= DENSE_REFINEMENT_MIN_VIEWS
        ):
            preset = replace(preset, dense_refinement=True)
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
        source = staged[thumbnail_source.name]
        camera = _camera_metadata(
            posed_model, thumbnail_source.name, source.path.name, normalized_from_colmap
        )
        thumbnail_metadata = {"type": "input_photo", "filename": source.path.name}
        if source.frame is not None:
            camera.update(
                source_kind="video_frame",
                source_timestamp_seconds=source.frame.timestamp_seconds,
                source_frame_index=source.frame.frame_index,
            )
            thumbnail_metadata.update(
                type="video_frame",
                timestamp_seconds=source.frame.timestamp_seconds,
                frame_index=source.frame.frame_index,
                clip_index=source.clip_index,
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
            "input_photos": len(stills),
            **({"input_videos": len(clips), **video_receipt} if clips else {}),
            "unique_photos": len(staged),
            "registered_photos": len(registered),
            "registered_filenames": [
                source.label
                for name, source in staged.items()
                if name in selected_names
            ],
            "unregistered_filenames": missed,
            "duplicate_filenames": duplicates,
            "components": registration.components,
            "sparse_points": model.num_points3D(),
            "mean_reprojection_error_px": model.compute_mean_reprojection_error(),
            "geometric_pairs": registration.geometric_pairs,
            "seed_depth_ratio": registration.depth_ratio,
            "normalization_scale": normalization_scale,
            "gaussians": gaussians,
            "training_steps": preset.steps,
            "axis_up": axis,
            "thumbnail_source": thumbnail_metadata,
        }
