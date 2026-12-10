import dataclasses
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pycolmap
from PIL import Image
from splatstudio import multiview


@dataclasses.dataclass
class SparseModel:
    images: tuple[int, ...]
    points: int

    def num_reg_images(self):
        return len(self.images)

    def num_points3D(self):
        return self.points

    def reg_image_ids(self):
        return self.images

    def compute_mean_reprojection_error(self):
        return 0.24


class MultiViewTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_duplicate_pixels_do_not_reach_registration(self):
        jpeg_free_pixels = Image.new("RGB", (16, 20), (28, 100, 201))
        inputs = [
            self.root / "photo.png",
            self.root / "same-view.bmp",
            self.root / "same-view-again.png",
        ]
        for path in inputs:
            jpeg_free_pixels.save(path)
        output = self.root / "output"
        with patch.object(pycolmap, "extract_features") as extract:
            with self.assertRaisesRegex(RuntimeError, "at least three distinct views"):
                multiview.reconstruct(
                    inputs, "object", "standard", output, lambda *_: None
                )
            extract.assert_not_called()
        self.assertFalse((output / "scene.ply").exists())
        self.assertFalse((output / "thumbnail.jpg").exists())

    def _write_pair_database(self, rows):
        database = self.root / "pairs.db"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TABLE two_view_geometries (pair_id INTEGER, config INTEGER, rows INTEGER)"
            )
            connection.executemany(
                "INSERT INTO two_view_geometries VALUES (?, ?, 50)",
                [
                    (pycolmap.image_pair_to_pair_id(a, b), int(config))
                    for a, b, config in rows
                ],
            )
        return database

    def test_single_perspective_component_with_misleading_depth_is_rejected(self):
        config = pycolmap.TwoViewGeometryConfiguration.PLANAR_OR_PANORAMIC
        database = self._write_pair_database([(1, 2, config), (1, 3, config)])
        model = SparseModel((1, 2, 3), 20_000)
        with (
            patch.object(multiview, "_seed_depth_ratio", return_value=0.14),
            self.assertRaisesRegex(RuntimeError, "too little 3D depth"),
        ):
            multiview._choose_component(
                {0: model}, multiview._geometric_pairs(database)
            )

    def test_usable_partial_component_wins_over_larger_degenerate_component(self):
        config = pycolmap.TwoViewGeometryConfiguration
        database = self._write_pair_database(
            [(1, 2, config.PLANAR_OR_PANORAMIC), (5, 6, config.UNCALIBRATED)]
        )
        degenerate = SparseModel((1, 2, 3, 4), 20_000)
        viable = SparseModel((5, 6, 7), 120)
        with patch.object(multiview, "_seed_depth_ratio", side_effect=[0.002, 0.28]):
            result = multiview._choose_component(
                {0: degenerate, 1: viable}, multiview._geometric_pairs(database)
            )
        self.assertEqual(result, (1, viable, 1, 0.28))

    def test_brush_iteration_progress_uses_end_to_end_fraction(self):
        callbacks = []
        with patch.object(multiview.subprocess, "Popen") as start:
            brush = start.return_value.__enter__.return_value
            brush.stdout = [b"initialized\n", b"[info] Refine iter 201, 1234 splats.\n"]
            brush.wait.return_value = 0
            multiview._train(
                self.root / "brush",
                self.root / "posed",
                self.root,
                multiview.PRESETS["standard"],
                self.root / "brush.log",
                lambda *args: callbacks.append(args),
            )
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(callbacks[0][0], "Training Gaussian splat")
        self.assertGreater(callbacks[0][1], 0.42)
        self.assertLess(callbacks[0][1], 0.93)

    def _write_ply(self, *, vertex_count=1, nan=False):
        ply = self.root / "scene.ply"
        fields = sorted(multiview.SPLAT_PROPERTIES)
        header = [
            "ply",
            "format binary_little_endian 1.0",
            "comment Vertical axis: y",
            f"element vertex {vertex_count}",
            *(f"property float {field}" for field in fields),
            "end_header",
        ]
        payload = [float("nan") if nan else 0.01] * len(fields)
        ply.write_bytes(
            ("\n".join(header) + "\n").encode("ascii")
            + struct.pack(f"<{len(payload)}f", *payload)
        )
        return ply

    def test_brush_ply_validation_requires_finite_complete_records(self):
        self.assertEqual(multiview._validate_export(self._write_ply()), (1, "y"))
        with self.assertRaisesRegex(RuntimeError, "non-finite"):
            multiview._validate_export(self._write_ply(nan=True))
        with self.assertRaisesRegex(RuntimeError, "payload size"):
            multiview._validate_export(self._write_ply(vertex_count=2))


if __name__ == "__main__":
    unittest.main()
