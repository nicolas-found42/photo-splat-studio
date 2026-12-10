"""Exercise native CPU pose and the installed Brush engine on pinned public photos."""
import argparse
from dataclasses import dataclass
import io
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from urllib.request import urlopen

import pycolmap
from PIL import Image, ImageOps
from ci_smoke import check_ply


ROOM_BASE = (
    "https://fb-baas-f32eacb9-8abb-11eb-b2b8-4857dd089e15.s3.amazonaws.com/"
    "EyefulTower/playroom_small/colmap/images_4/"
)
ROOM_PHOTOS = {
    "41_DSC0029_11.jpg": "890e7ded9dd6485ba39e1b80074fde469d968fdb0fc375f14926830b9fd5998f",
    "42_DSC0029_20.jpg": "d8fa896d0a0657b4caf20976f74f96e2af967713806106f383d0aee507f719e2",
    "43_DSC0029_29.jpg": "3058da8b7ea1aa998f230e6188ac2a563fd991e7488e4124a030c6e37653c469",
    "44_DSC0029_38.jpg": "ec7afea6b0a9d0688a46df49135195d49bcde8fcc148ebf5b1a4c4a2b3479693",
}


BOWL_BASE = (
    "https://huggingface.co/datasets/promc/reconstruction-scenes/resolve/"
    "bb2ec30fd17ffb65e24ab40e713517d0c65de41b/chili-salmon-bowl/images/"
)
BOWL_PHOTOS = {
    "IMG_20260201_161532.jpg": "dd3d1d0e06f68938c7bfb6a7d3b849531086185735bb85423f64aee49131dd35",
    "IMG_20260201_161535.jpg": "284ab0cac595f8e1f3af1ad252e7930962d4372dd769f7f8884a94a1a36c423f",
    "IMG_20260201_161537.jpg": "1a1656a351af9da435d9b41621fc07504287445d74a01a0cfcd41ad79ac39119",
    "IMG_20260201_161538.jpg": "d27dcdf703a9116e9012030e62a95af09b7dca99b9ce5647f8024a0abd48ac3c",
    "IMG_20260201_161540.jpg": "c87ea6c81c0905d1af9348ac7f97a844b4ee9f207cc5accbafb1b0fbf72974c4",
    "IMG_20260201_161542.jpg": "71da74b58ae65d0377cf74a951500bdbee4419f44f4a47cc59db26304173bb7b",
    "IMG_20260201_161543.jpg": "1b6c5924340d45d50583204335926cf8a0993d3df6986f8c5ca5d07c8f11cc06",
    "IMG_20260201_161545.jpg": "ade28f9f28d0737dc032f41569939b90f38a2e762fd108ed650630e7efbb7914",
}


@dataclass(frozen=True)
class Fixture:
    base: str
    photos: dict[str, str]
    camera_mode: pycolmap.CameraMode
    camera_model: str
    focal_factor: float
    resize: bool = False


FIXTURE_ROOM = Fixture(
    ROOM_BASE, ROOM_PHOTOS, pycolmap.CameraMode.PER_IMAGE, "SIMPLE_PINHOLE", 0.263,
)
FIXTURE_BOWL = Fixture(
    BOWL_BASE, BOWL_PHOTOS, pycolmap.CameraMode.SINGLE, "SIMPLE_RADIAL", 1.2, True,
)


def prepare(output, fixture):
    scene = output / "scene"
    images = scene / "images"
    models = scene / "sparse"
    images.mkdir(parents=True)
    models.mkdir()
    for name, expected in fixture.photos.items():
        with urlopen(fixture.base + name, timeout=20) as response:
            data = response.read(4_000_001)
        if len(data) > 4_000_000 or sha256(data).hexdigest() != expected:
            raise RuntimeError(f"Public fixture did not match SHA-256: {name}")
        path = images / name
        if fixture.resize:
            with Image.open(io.BytesIO(data)) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
                image.thumbnail((640, 640), Image.Resampling.LANCZOS)
                image.save(path, quality=96, subsampling=0)
        else:
            path.write_bytes(data)
    return scene, images, models


def pose(images, models, database, fixture):
    extraction = pycolmap.FeatureExtractionOptions(use_gpu=False, num_threads=4)
    # Initialization used in the previous cross-runtime fixture test.
    reader = pycolmap.ImageReaderOptions(
        camera_model=fixture.camera_model, default_focal_length_factor=fixture.focal_factor,
    )
    pycolmap.extract_features(
        database, images, camera_mode=fixture.camera_mode,
        reader_options=reader, extraction_options=extraction, device=pycolmap.Device.cpu,
    )
    matching = pycolmap.FeatureMatchingOptions(use_gpu=False, num_threads=4)
    pycolmap.match_exhaustive(database, matching_options=matching, device=pycolmap.Device.cpu)
    mapping = pycolmap.IncrementalPipelineOptions(
        num_threads=4, min_model_size=3, random_seed=42,
    )
    reconstructions = pycolmap.incremental_mapping(database, images, models, options=mapping)
    if set(reconstructions) != {0}:
        raise RuntimeError(f"Expected one connected model, found {list(reconstructions)}")
    model = reconstructions[0]
    expected_images = len(list(images.glob("*.jpg")))
    if model.num_reg_images() != expected_images or model.num_points3D() < 30:
        raise RuntimeError(f"Reconstruction did not recover all views: {model.summary()}")
    return {"registered": model.num_reg_images(), "points3d": model.num_points3D()}


def render(brush, scene, output, environment=None, timeout=180):
    output.mkdir(parents=True, exist_ok=True)
    log = output / "brush.log"
    with log.open("wb") as stream:
        run = subprocess.run(
            [str(brush), str(scene), "--total-steps", "20", "--max-resolution", "320",
             "--max-splats", "20000", "--export-path", str(output), "--export-name", "scene.ply"],
            env={**os.environ, "RUST_LOG": "info", **(environment or {})},
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    if run.returncode != 0:
        details = log.read_text(encoding="utf-8", errors="replace")
        print(details[-2400:], flush=True)
        lowered = details.lower()
        if any(message in lowered for message in (
            "no possible adapter", "failed to find an adapter", "no adapter",
        )):
            return {"status": "unavailable", "reason": "Brush found no compatible graphics adapter"}
        raise RuntimeError(f"Brush exited with {run.returncode}, see {log}")
    adapter = next(
        (line.partition("Using adapter ")[2] for line in log.read_text(encoding="utf-8").splitlines()
         if "Using adapter " in line),
        None,
    )
    return {"status": "passed", "adapter": adapter, "ply": check_ply(output / "scene.ply")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    args = parser.parse_args()
    output = args.proof.resolve()
    output.mkdir(parents=True)
    brush_name = "brush.exe" if os.name == "nt" else "brush"
    brush = args.worker.resolve().parent / "_internal" / "assets" / brush_name
    if not brush.is_file():
        raise RuntimeError(f"Installed Brush executable is missing: {brush}")
    scene, photos, models = prepare(output, FIXTURE_ROOM)
    result = {"pycolmap": pycolmap.__version__, "pose": pose(photos, models, output / "pose.db", FIXTURE_ROOM)}
    (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Verified native pose: {result}", flush=True)
    result["brush"] = render(brush, scene, output)
    (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Installed multiview smoke: {result}", flush=True)


if __name__ == "__main__":
    main()
