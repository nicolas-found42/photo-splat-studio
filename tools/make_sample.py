"""Build the optional beginner capture from a pinned CC0 public photo set."""
import argparse
import io
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image, ImageOps


DATASET = "promc/reconstruction-scenes"
REVISION = "bb2ec30fd17ffb65e24ab40e713517d0c65de41b"
IMAGES = "chili-salmon-bowl/images"
HELD_OUT = {"IMG_20260201_161457", "IMG_20260201_161545", "IMG_20260201_161607", "IMG_20260201_161629"}
GUIDE = f"""Photo Splat Studio sample · Chili salmon bowl

1. Extract this ZIP into a folder.
2. In Photo Splat Studio choose Add Photos. Select one image in Photos to see a limited-view preview.
3. For a reconstruction, start a new job. Select all 47 images in Photos and choose Object and Standard.
4. When the job finishes, choose Open in Blender. Start near the captured angle and orbit slowly.

The table and background are part of the recorded scene. Moving well above or below the capture path can reveal gaps.
The public research evaluation held out four of the original 51 views. This sample contains only its training photos.

Photographs by promc, published under CC0 1.0. These copies were oriented and resized to fit 640 pixels.
https://huggingface.co/datasets/{DATASET}/tree/{REVISION}/chili-salmon-bowl
https://creativecommons.org/publicdomain/zero/1.0/
"""


def make_sample(source: Path, output: Path) -> None:
    photos = sorted(source.glob("*.jpg"))
    if len(photos) != 51 or not HELD_OUT.issubset(photo.stem for photo in photos):
        raise ValueError("Expected the pinned 51-photo chili-salmon-bowl capture.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as archive:
        archive.writestr("Read me.txt", GUIDE, compress_type=ZIP_DEFLATED)
        for photo in photos:
            if photo.stem in HELD_OUT:
                continue
            with Image.open(photo) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            blob = io.BytesIO()
            image.save(blob, format="JPEG", quality=95, subsampling=0)
            archive.writestr(f"Photos/{photo.name}", blob.getvalue(), compress_type=ZIP_STORED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--images", type=Path, help="Already downloaded original image directory")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        if args.images is None:
            subprocess.run(["hf", "download", DATASET, "--repo-type", "dataset", "--revision", REVISION,
                            "--include", IMAGES + "/*.jpg", "--local-dir", temp], check=True)
        make_sample(args.images or Path(temp) / IMAGES, args.output)
