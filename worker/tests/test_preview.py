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
        np.testing.assert_allclose(np.linalg.norm(records[:, 13:17], axis=1), 1, atol=1e-6)
        self.assertTrue(np.any(np.abs(records[:, 14:17]) > 0.05))
        self.assertEqual(self.progress[-1][1], 1.0)
        fractions = [fraction for _, fraction in self.progress]
        self.assertEqual(fractions, sorted(fractions))

    def test_slanted_surface_projects_to_original_sampling_footprint(self):
        x = np.array([0.24], dtype=np.float32)
        y = np.array([-0.16], dtype=np.float32)
        size = np.array([[0.1]], dtype=np.float32)
        slope_x = np.array([[0.85]], dtype=np.float32)
        slope_y = np.array([[-0.32]], dtype=np.float32)
        records = np.zeros((1, 1, 17), dtype=np.float32)
        preview._write_surface_covariance(records, x, y, size, slope_x, slope_y)

        scales = np.exp(records[0, 0, 10:13])
        w, a, b, c = records[0, 0, 13:17]
        skew = np.array([[0, -c, b], [c, 0, -a], [-b, a, 0]])
        rotation = np.eye(3) + 2 * w * skew + 2 * skew @ skew
        basis = rotation * scales
        normal = np.array([0.85, -0.32, 1 + 0.24 * 0.85 + 0.16 * 0.32])
        np.testing.assert_allclose(basis[:, :2].T @ normal, [0, 0], atol=1e-7)
        project = np.array([[1, 0, 0.24], [0, 1, -0.16]]) / size.item()
        tangents = project @ basis[:, :2]
        np.testing.assert_allclose(tangents @ tangents.T, np.eye(2) * preview._SURFACE_RADIUS**2, atol=1e-6)

    def test_gradient_does_not_join_two_depth_layers(self):
        distance = np.array([[2, 2, 2, 6, 6, 6]], dtype=np.float32)
        np.testing.assert_array_equal(preview._surface_gradient(distance, axis=1, focal=100), 0)
        np.testing.assert_array_equal(preview._surface_gradient(distance, axis=0, focal=100), 0)

    def test_extreme_portrait_still_serializes_finite_covariances(self):
        output = self.root / "narrow.ply"
        color = Image.new("RGB", (1, 896), (14, 76, 226))
        distance = np.resize(np.array([1.5, 3.5, 6.0], dtype=np.float32), (896, 1))
        preview._write_gaussian_ply(output, color, distance, 0.85)
        records = np.frombuffer(output.read_bytes().split(b"end_header\n")[1], dtype="<f4").reshape(-1, 17)
        self.assertTrue(np.isfinite(records).all())
        self.assertEqual(len(records), 896)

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
