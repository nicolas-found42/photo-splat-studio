import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import ExifTags, Image
from splatstudio import intrinsics, preview


class IntrinsicsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_diagonal_equivalence_matches_a_full_frame_image(self):
        focal = intrinsics.focal_pixels_from_35mm
        self.assertAlmostEqual(focal(50, 3600, 2400), 5000)
        self.assertAlmostEqual(focal(50, 2400, 3600), 5000)
        self.assertAlmostEqual(focal(24, 960, 720), 665.6402354702751)
        self.assertAlmostEqual(focal(24, 480, 360), focal(24, 960, 720) / 2)

    def test_missing_zero_and_invalid_equivalents_are_ignored(self):
        tag = ExifTags.Base.FocalLengthIn35mmFilm
        image = Image.new("RGB", (60, 40))
        self.assertIsNone(intrinsics.exif_focal_length_35mm(image))
        for value in (0, -5, "bad", (24, 35), 65536):
            with self.subTest(value=value):
                image.getexif()[tag] = value
                self.assertIsNone(intrinsics.exif_focal_length_35mm(image))
        image.getexif()[tag] = 35
        self.assertEqual(intrinsics.exif_focal_length_35mm(image), 35)

    def test_nested_exif_and_orientation_feed_the_preview_camera_and_ply(self):
        original = self.root / "rotated.jpg"
        image = Image.new("RGB", (120, 80), (200, 70, 30))
        exif = image.getexif()
        exif[ExifTags.Base.Orientation] = 6
        exif[ExifTags.IFD.Exif] = {ExifTags.Base.FocalLengthIn35mmFilm: 50}
        image.save(original, exif=exif)

        with Image.open(original) as stored:
            self.assertNotIn(ExifTags.Base.FocalLengthIn35mmFilm, stored.getexif())
            self.assertEqual(intrinsics.exif_focal_length_35mm(stored), 50)

        camera, first_vertex = self.reconstruct(original)
        self.assertEqual(camera["source_size"], [80, 120])
        self.assertEqual(camera["raster_size"], [299, 448])
        self.assertEqual(camera["camera_calibration_source"], "exif_focal_length_35mm")
        self.assertEqual(camera["focal_length_35mm"], 50)
        expected_focal = 50 * math.hypot(299, 448) / math.hypot(36, 24)
        self.assertAlmostEqual(camera["fx"], expected_focal)
        self.assertAlmostEqual(camera["fy"], expected_focal)
        self.assertAlmostEqual(
            camera["horizontal_fov_degrees"],
            math.degrees(2 * math.atan(299 / (2 * expected_focal))),
        )
        x, y, z = first_vertex
        self.assertAlmostEqual(x * camera["fx"] / -z + camera["cx"], 0.5, places=4)
        self.assertAlmostEqual(-y * camera["fy"] / -z + camera["cy"], 0.5, places=4)

    def test_missing_focal_equivalent_keeps_centered_62_degree_fallback(self):
        original = self.root / "without-focal-equivalent.jpg"
        image = Image.new("RGB", (120, 80))
        exif = image.getexif()
        exif[ExifTags.IFD.Exif] = {ExifTags.Base.FocalLength: 5}
        image.save(original, exif=exif)

        camera, _ = self.reconstruct(original)
        self.assertEqual(camera["camera_calibration_source"], "assumed_horizontal_fov")
        self.assertNotIn("focal_length_35mm", camera)
        self.assertEqual(camera["horizontal_fov_degrees"], 62.0)
        self.assertAlmostEqual(camera["fx"], 448 / (2 * math.tan(math.radians(31))))

    def reconstruct(self, source):
        model = self.root / "depth-dynamic.onnx"
        model.touch()
        output = self.root / "preview"
        depth = np.tile(np.linspace(1, 4, 24, dtype=np.float32), (16, 1))
        with (
            patch.object(preview, "asset", return_value=model),
            patch.object(preview, "_estimate_depth", return_value=(depth, (24, 16))),
        ):
            preview.reconstruct([source], "auto", "standard", output, lambda *_: None)
        camera = json.loads((output / "camera.json").read_text(encoding="utf-8"))
        ply = (output / "scene.ply").read_bytes().split(b"end_header\n", 1)[1]
        return camera, np.frombuffer(ply, dtype="<f4", count=3).astype(float)
