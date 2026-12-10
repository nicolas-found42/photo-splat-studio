import dataclasses
import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pycolmap
from PIL import Image
from splatstudio import multiview, video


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

    def image(self, image_id):
        return SimpleNamespace(name=f"view_{image_id}.jpg")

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
            with self.assertRaisesRegex(RuntimeError, "at least two distinct views"):
                multiview.reconstruct(
                    inputs, "object", "standard", output, lambda *_: None
                )
            extract.assert_not_called()
        self.assertFalse((output / "scene.ply").exists())
        self.assertFalse((output / "thumbnail.jpg").exists())

    def test_two_distinct_photos_reach_registration(self):
        inputs = [self.root / "first.png", self.root / "second.png"]
        for path, color in zip(inputs, [(40, 60, 200), (80, 70, 90)], strict=True):
            Image.new("RGB", (16, 20), color).save(path)
        brush = self.root / "brush"
        brush.touch()
        with (
            patch.object(multiview, "asset", return_value=brush),
            patch.object(
                pycolmap,
                "extract_features",
                side_effect=RuntimeError("registration reached"),
            ),
            self.assertRaisesRegex(RuntimeError, "registration reached"),
        ):
            multiview.reconstruct(
                inputs, "object", "standard", self.root, lambda *_: None
            )

    def test_duplicate_pair_fails_before_registration(self):
        original = self.root / "original.png"
        duplicate = self.root / "duplicate.png"
        Image.new("RGB", (16, 20), (40, 60, 200)).save(original)
        duplicate.write_bytes(original.read_bytes())
        with (
            patch.object(pycolmap, "extract_features") as extract,
            self.assertRaisesRegex(RuntimeError, "different positions"),
        ):
            multiview.reconstruct(
                [original, duplicate], "object", "standard", self.root, lambda *_: None
            )
        extract.assert_not_called()
        self.assertFalse((self.root / "scene.ply").exists())

    def test_duplicate_among_three_photos_preserves_two_distinct_views(self):
        first, second, duplicate = (self.root / f"{index}.png" for index in range(3))
        Image.new("RGB", (16, 20), "red").save(first)
        Image.new("RGB", (16, 20), "blue").save(second)
        duplicate.write_bytes(first.read_bytes())
        brush = self.root / "brush"
        brush.touch()
        with (
            patch.object(multiview, "asset", return_value=brush),
            patch.object(
                multiview, "_register", side_effect=RuntimeError("reached")
            ) as register,
            self.assertRaisesRegex(RuntimeError, "reached"),
        ):
            multiview.reconstruct(
                [first, second, duplicate],
                "auto",
                "standard",
                self.root,
                lambda *_: None,
            )
        self.assertTrue(register.call_args.args[5])
        self.assertEqual(len(register.call_args.args[1]), 2)

    def test_unregistered_still_falls_back_to_verified_pair(self):
        images = self.root / "images"
        images.mkdir()
        pair = SparseModel((1, 2), 120)
        stages = []
        with (
            patch.object(pycolmap, "extract_features"),
            patch.object(pycolmap, "match_exhaustive") as match,
            patch.object(
                pycolmap, "incremental_mapping", side_effect=[{}, {0: pair}]
            ) as map_model,
            patch.object(multiview, "_geometric_pairs", return_value=[(1, 2)]),
            patch.object(multiview, "_seed_depth_ratio", return_value=0.2),
        ):
            result = multiview._register(
                images,
                {},
                False,
                multiview.PRESETS["standard"],
                2,
                False,
                lambda stage, _: stages.append(stage),
            )
        match.assert_called_once()
        self.assertEqual(result.names, {"view_1.jpg", "view_2.jpg"})
        self.assertEqual(result.model_path, self.root / "sparse-pair" / "0")
        self.assertIn("Checking smaller connected view sets", stages)
        self.assertFalse(
            map_model.call_args.kwargs["options"].triangulation.ignore_two_view_tracks
        )

    def test_two_view_mapping_retains_two_view_tracks_without_structureless_fallback(
        self,
    ):
        ordinary = multiview._mapping_options(threads=2, two_view=False)
        defaults = pycolmap.IncrementalPipelineOptions(num_threads=2, random_seed=42)
        self.assertEqual(ordinary.todict(), defaults.todict())

        pair = multiview._mapping_options(threads=2, two_view=True)
        self.assertEqual(pair.min_model_size, 2)
        self.assertFalse(pair.triangulation.ignore_two_view_tracks)
        self.assertFalse(pair.structure_less_registration_fallback)
        self.assertGreater(pair.mapper.init_min_tri_angle, 0)

    def test_two_view_component_rejects_degenerate_geometry(self):
        model = SparseModel((1, 2), 120)
        with patch.object(multiview, "_seed_depth_ratio", return_value=0.15):
            self.assertEqual(
                multiview._choose_component({0: model}, [(1, 2)], 2),
                (0, model, 1, 0.15),
            )
            with self.assertRaisesRegex(RuntimeError, "too little 3D depth"):
                multiview._choose_component({0: model}, [], 2)
        with (
            patch.object(multiview, "_seed_depth_ratio", return_value=0.003),
            self.assertRaisesRegex(RuntimeError, "too little 3D depth"),
        ):
            multiview._choose_component({0: model}, [(1, 2)], 2)

    def _video_registration(self, stage, times, registered):
        images = self.root / stage / "images"
        images.mkdir(parents=True)
        staged = {}
        for number, stamp in enumerate(times):
            name = f"view_{number:05d}.jpg"
            frame = video.VideoView(images / name, stamp, number, 20, 20, 20, 20, 0)
            staged[name] = multiview._ViewSource(Path("walk.mp4"), frame, 0)
        return multiview._Registration(
            images,
            staged,
            self.root / stage / "sparse",
            None,
            1,
            0.1,
            1,
            (),
            frozenset(list(staged)[index] for index in registered),
        )

    def test_complete_video_does_not_retry(self):
        ready = self._video_registration("base", range(12), range(12))
        receipt = {"frame_count": 12, "videos": []}
        with patch.object(multiview, "_stage_video_views") as sample:
            result = multiview._recover_video_coverage(
                ready, receipt, [Path("walk.mp4")], self.root, 2, lambda *_: None
            )
        self.assertEqual(result, (ready, receipt, None))
        sample.assert_not_called()
        self.assertFalse((self.root / "video-sampling-first.json").exists())

    def test_fragmented_video_selects_one_denser_attempt_before_training(self):
        base = self._video_registration("base", range(12), [0, 1, 2, 10, 11])
        better = self._video_registration("better", range(12), range(12))

        with (
            patch.object(
                multiview,
                "_stage_video_views",
                return_value={"frame_count": 12, "videos": []},
            ) as sample,
            patch.object(multiview, "_register", return_value=better) as register,
        ):
            chosen, receipt, warning = multiview._recover_video_coverage(
                base,
                {"frame_count": 11, "videos": []},
                [Path("walk.mp4")],
                self.root,
                2,
                lambda *_: None,
            )

        self.assertIs(chosen, better)
        self.assertIn("recovered additional camera coverage", warning)
        self.assertEqual(receipt["coverage_recovery"]["selected_attempt"], "dense")
        self.assertEqual(
            json.loads((self.root / "video-sampling.json").read_text())["frame_count"],
            12,
        )
        self.assertEqual(
            json.loads((self.root / "video-sampling-first.json").read_text())[
                "frame_count"
            ],
            11,
        )
        self.assertTrue((self.root / "video-sampling-retry.json").is_file())
        sample.assert_called_once()
        self.assertEqual(sample.call_args.kwargs["frame_budget"], 80)
        register.assert_called_once()

    def test_failed_dense_registration_retains_initial_video_and_receipt(self):
        base = self._video_registration("base", range(12), [0, 1, 2, 10, 11])
        with (
            patch.object(
                multiview,
                "_stage_video_views",
                return_value={"frame_count": 20, "videos": []},
            ),
            patch.object(
                multiview, "_register", side_effect=RuntimeError("could not register")
            ),
        ):
            chosen, receipt, warning = multiview._recover_video_coverage(
                base,
                {"frame_count": 12, "videos": []},
                [Path("walk.mp4")],
                self.root,
                2,
                lambda *_: None,
            )

        self.assertIs(chosen, base)
        self.assertIn("Kept the first", warning)
        self.assertEqual(
            receipt["coverage_recovery"],
            {"attempted": True, "selected_attempt": "initial", "retry_failed": True},
        )
        self.assertEqual(
            json.loads((self.root / "video-sampling.json").read_text())["frame_count"],
            12,
        )
        self.assertEqual(
            json.loads((self.root / "video-sampling-retry.json").read_text())[
                "frame_count"
            ],
            20,
        )

    def test_retry_reuses_good_clip_and_reserves_its_share_of_budget(self):
        base = self._video_registration("base", range(12), [0, 1, 2, 10, 11])
        other = self._video_registration("other", range(10), range(10))
        connected = {}
        for number, source in enumerate(other.staged.values(), start=12):
            name = f"view_{number:05d}.jpg"
            (base.image_dir / name).write_bytes(b"already sampled")
            connected[name] = dataclasses.replace(source, clip_index=1)
        base = dataclasses.replace(
            base,
            staged={**base.staged, **connected},
            names=base.names | connected.keys(),
        )
        receipt = {
            "frame_count": 22,
            "videos": [
                {"clip_index": 0, "selected_frames": 12},
                {"clip_index": 1, "selected_frames": 10},
            ],
        }

        def inspect_retry(clips, images, staged, *_args, frame_budget, clip_indices):
            self.assertEqual(clips, [Path("torn.mp4")])
            self.assertEqual(clip_indices, [0])
            self.assertEqual(frame_budget, 70)
            self.assertEqual(len(staged), 10)
            self.assertTrue(all(source.clip_index == 1 for source in staged.values()))
            self.assertTrue(
                all(
                    path.read_bytes() == b"already sampled"
                    for path in images.glob("*.jpg")
                )
            )
            return {
                "frame_count": 1,
                "videos": [{"clip_index": 0, "selected_frames": 1}],
            }

        with (
            patch.object(multiview, "_stage_video_views", side_effect=inspect_retry),
            patch.object(
                multiview, "_register", side_effect=RuntimeError("no viable map")
            ),
        ):
            multiview._recover_video_coverage(
                base,
                receipt,
                [Path("torn.mp4"), Path("good.mp4")],
                self.root,
                2,
                lambda *_: None,
            )
        retry = json.loads((self.root / "video-sampling-retry.json").read_text())
        self.assertEqual(retry["frame_count"], 11)
        self.assertEqual(
            retry["videos"],
            [{"clip_index": 0, "selected_frames": 1}, receipt["videos"][1]],
        )

    def test_dense_retry_cannot_drop_another_connected_clip(self):
        fragmented = multiview._ClipCoverage(24, 10, 19.0, 9.0)
        connected = multiview._ClipCoverage(24, 24, 19.0, 1.0)
        improved = multiview._ClipCoverage(40, 39, 19.0, 1.0)
        lost = multiview._ClipCoverage(40, 0, 19.0, 19.0)
        self.assertTrue(fragmented.fragmented)
        self.assertFalse(connected.fragmented)
        self.assertFalse(
            multiview._prefer_dense_coverage([fragmented, connected], [improved, lost])
        )
        self.assertTrue(
            multiview._prefer_dense_coverage(
                [fragmented, connected], [improved, improved]
            )
        )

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
        self.assertNotIn("--growth-select-fraction", start.call_args.args[0])

    def test_dense_photo_training_passes_measured_refinement_parameters(self):
        preset = dataclasses.replace(
            multiview.PRESETS["standard"], dense_refinement=True
        )
        with patch.object(multiview.subprocess, "Popen") as start:
            brush = start.return_value.__enter__.return_value
            brush.stdout = []
            brush.wait.return_value = 0
            multiview._train(
                self.root / "brush",
                self.root / "posed",
                self.root,
                preset,
                self.root / "brush.log",
                lambda *_: None,
            )
        command = start.call_args.args[0]
        self.assertEqual(
            command[-2:], ["--growth-select-fraction", "0.12"]
        )

    def test_camera_metadata_uses_the_same_normalized_world_as_the_splat(self):
        model = pycolmap.Reconstruction()
        model.add_camera_with_trivial_rig(
            pycolmap.Camera(
                camera_id=1,
                model="PINHOLE",
                width=640,
                height=480,
                params=[510, 505, 321, 238],
            )
        )
        original = pycolmap.Rigid3d(pycolmap.Rotation3d(), [0.5, -1.0, 2.0])
        model.add_image_with_trivial_frame(
            pycolmap.Image(name="view.jpg", image_id=1, camera_id=1), original
        )
        normalized = pycolmap.Sim3d(2.0, pycolmap.Rotation3d(), [1, 2, 3])
        model.transform(normalized)

        result = multiview._camera_metadata(
            model, "view.jpg", "capture.jpg", normalized
        )
        json.dumps(result, allow_nan=False)
        source_point = np.array([0.25, 0.2, 3.0, 1.0])
        normalized_point = np.append(
            np.asarray(result["world_from_colmap"]) @ source_point, 1.0
        )
        expected = original.matrix() @ source_point
        actual = np.asarray(result["world_to_camera"]) @ normalized_point
        np.testing.assert_allclose(actual[:2] / actual[2], expected[:2] / expected[2])
        self.assertEqual((result["width"], result["height"]), (640, 480))
        self.assertEqual((result["fx"], result["fy"]), (510, 505))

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
