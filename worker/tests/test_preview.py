import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from splatstudio import preview


class PreviewTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.model = self.root / "depth-dynamic.onnx"
        self.model.touch()
        self.photo = self.root / "photo.jpg"
        self.output = self.root / "result"
        self.progress = []

    def record_progress(self, stage, fraction):
        self.progress.append((stage, fraction))

    def test_exif_orientation_and_standard_gaussian_output(self):
        image = Image.new("RGB", (60, 40), (204, 66, 37))
        exif = image.getexif()
        exif[274] = 6
        image.save(self.photo, exif=exif)
        predicted = np.tile(np.linspace(1, 6, 25, dtype=np.float32), (20, 1))

        with (
            patch.object(preview, "asset", return_value=self.model) as asset,
            patch.object(preview, "_estimate_depth", return_value=(predicted, (25, 20))),
        ):
            result = preview.reconstruct([self.photo], "object", "standard", self.output, self.record_progress)

        asset.assert_called_once_with("depth-dynamic.onnx")
        self.assertTrue(any("background" in warning for warning in result["warnings"]))
        camera = json.loads((self.output / "camera.json").read_text(encoding="utf-8"))
        self.assertEqual(camera["source_size"], [40, 60])
        self.assertEqual(camera["raster_size"], [299, 448])
        self.assertEqual([camera["width"], camera["height"]], [299, 448])
        np.testing.assert_array_equal(camera["world_to_camera"], np.diag([1, -1, -1, 1]))
        with Image.open(self.output / "thumbnail.jpg") as thumbnail:
            self.assertEqual(thumbnail.size, (40, 60))
            self.assertNotIn(274, thumbnail.getexif())

        header, body = (self.output / "scene.ply").read_bytes().split(b"end_header\n")
        self.assertIn(b"format binary_little_endian 1.0", header)
        self.assertIn(b"element vertex 133952", header)
        self.assertIn(b"property float f_dc_0", header)
        self.assertIn(b"property float opacity", header)
        records = np.frombuffer(body, dtype="<f4").reshape(-1, 17)
        self.assertEqual(len(records), 133952)
        self.assertTrue(np.isfinite(records).all())
        self.assertAlmostEqual(float(records[:, 2].min()), -6.0)
        self.assertAlmostEqual(float(records[:, 2].max()), -1.5)
        self.assertTrue(np.all(records[:, 10] > records[:, 12]))
        self.assertTrue(np.all(records[:, 13] == 1))
        self.assertEqual(self.progress[-1][1], 1.0)
        fractions = [fraction for _, fraction in self.progress]
        self.assertEqual(fractions, sorted(fractions))

    def test_bad_file_does_not_start_the_model_or_write_outputs(self):
        self.photo.write_bytes(b"not an image")
        with patch.object(preview, "asset") as asset:
            with self.assertRaisesRegex(ValueError, "Could not read photo.jpg"):
                preview.reconstruct([self.photo], "room", "standard", self.output, self.record_progress)
        asset.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_flat_depth_reports_failure_without_preview_outputs(self):
        Image.new("RGB", (24, 24)).save(self.photo)
        with (
            patch.object(preview, "asset", return_value=self.model),
            patch.object(preview, "_estimate_depth", return_value=(np.zeros((8, 8)), (8, 8))),
        ):
            with self.assertRaisesRegex(ValueError, "did not provide usable depth"):
                preview.reconstruct([self.photo], "room", "high", self.output, self.record_progress)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
