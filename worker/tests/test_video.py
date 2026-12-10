import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np
import pycolmap
from PIL import Image
from splatstudio import multiview, video

TIME_BASE = Fraction(1, 1000)
VARIABLE_TIMESTAMPS = (0, 44, 120, 360, 670, 910, 1270, 1590, 1930)


def texture(seed):
    random = np.random.default_rng(seed)
    tiles = random.integers(35, 220, size=(6, 10, 3), dtype=np.uint8)
    return np.repeat(np.repeat(tiles, 16, axis=0), 16, axis=1)


def write_clip(path, images, timestamps, *, rotation=0):
    # MPEG-4 Part 2 is available through the bundled decoder libraries.
    # Explicit presentation timestamps let one fixture exercise irregular cadence.
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=30)
        stream.height, stream.width = images[0].shape[:2]
        stream.pix_fmt = "yuv420p"
        stream.codec_context.time_base = TIME_BASE
        if rotation:
            stream.set_display_rotation(rotation)
        for pixels, stamp in zip(images, timestamps, strict=True):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts = stamp
            frame.time_base = TIME_BASE
            output.mux(stream.encode(frame))
        output.mux(stream.encode())


class VideoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def sample(self, clip, *, limit=24, resolution=160):
        destination = self.root / "sampled"
        destination.mkdir()
        return video.sample_video(clip, destination, limit=limit, resolution=resolution)

    def test_vfr_sampling_uses_presentation_time_with_unknown_frame_count(self):
        clip = self.root / "irregular.mkv"
        images = [texture(index) for index in range(len(VARIABLE_TIMESTAMPS))]
        write_clip(clip, images, VARIABLE_TIMESTAMPS)
        with av.open(str(clip)) as source:
            self.assertEqual(source.streams.video[0].frames, 0)

        sample = self.sample(clip, limit=5)
        timestamps_ms = [
            round(frame.timestamp_seconds * 1000) for frame in sample.frames
        ]
        self.assertGreaterEqual(len(timestamps_ms), 3)
        self.assertLessEqual(len(timestamps_ms), 5)
        self.assertEqual(timestamps_ms, sorted(set(timestamps_ms)))
        self.assertTrue(set(timestamps_ms).issubset(VARIABLE_TIMESTAMPS), timestamps_ms)
        self.assertGreaterEqual(timestamps_ms[-1], 1270)
        self.assertEqual(sample.decoded_frames, len(images))
        self.assertGreaterEqual(sample.duration_seconds, 1.9)
        self.assertTrue(all(frame.path.is_file() for frame in sample.frames))

    def test_quarter_turn_display_metadata_changes_pixels_and_aspect(self):
        clip = self.root / "phone portrait.MOV"
        pixels = np.zeros((96, 160, 3), dtype=np.uint8)
        pixels[:, :80] = (240, 8, 8)
        pixels[:, 80:] = (8, 8, 240)
        write_clip(clip, [pixels] * 3, (0, 350, 700), rotation=90)
        self.assertTrue(video.is_video(clip))
        with av.open(str(clip)) as source:
            self.assertEqual(next(source.decode(video=0)).rotation, 90)

        sample = self.sample(clip)
        with Image.open(sample.frames[0].path) as image:
            self.assertEqual(image.size, (96, 160))
            top = image.getpixel((48, 25))
            bottom = image.getpixel((48, 135))
        self.assertGreater(top[2], top[0] + 100)
        self.assertGreater(bottom[0], bottom[2] + 100)

    def test_near_duplicates_are_not_counted_as_independent_views(self):
        clip = self.root / "paused.mp4"
        first = texture(40)
        second = texture(42)
        pictures = [first, first + 1, first + 2, second, second + 1, second + 2]
        write_clip(clip, pictures, (0, 300, 650, 990, 1340, 1690))

        sample = self.sample(clip)
        self.assertEqual(len(sample.frames), 2)
        self.assertEqual(sample.decoded_frames, len(pictures))
        self.assertLess(sample.frames[0].timestamp_seconds, 0.99)
        self.assertGreaterEqual(sample.frames[1].timestamp_seconds, 0.99)

    def test_two_distinct_frames_in_a_short_clip_are_decoded(self):
        clip = self.root / "brief.mp4"
        write_clip(clip, [texture(20), texture(21)], (0, 100))

        sample = self.sample(clip)
        self.assertEqual(sample.decoded_frames, 2)
        self.assertEqual(len(sample.frames), 2)
        self.assertAlmostEqual(sample.frames[0].timestamp_seconds, 0.0)
        self.assertAlmostEqual(sample.frames[1].timestamp_seconds, 0.1, places=3)

    def test_unrelated_video_views_get_capture_guidance(self):
        clip = self.root / "mismatched-views.mp4"
        write_clip(clip, [texture(70), texture(82)], (0, 100))
        brush = self.root / "brush"
        brush.touch()
        output = self.root / "output"
        with (
            patch.object(multiview, "asset", return_value=brush),
            patch.object(multiview, "_train") as train,
            self.assertRaisesRegex(RuntimeError, r"Capture .*overlapping views .*visible texture"),
        ):
            multiview.reconstruct(
                [clip], "auto", "standard", output, lambda *_: None
            )
        train.assert_not_called()
        receipt = json.loads((output / "video-sampling.json").read_text())
        self.assertEqual(receipt["frame_count"], 2)
        self.assertFalse((output / "scene.ply").exists())

    def test_corrupt_clip_reports_the_input_without_staged_views(self):
        damaged = self.root / "damaged.mp4"
        damaged.write_bytes(b"not a multimedia container")
        with self.assertRaisesRegex(RuntimeError, r"damaged\.mp4"):
            self.sample(damaged)
        self.assertEqual(list((self.root / "sampled").glob("*.jpg")), [])

    def test_static_and_one_frame_clips_do_not_reach_registration(self):
        short = self.root / "one-frame.mp4"
        static = self.root / "tripod.mp4"
        picture = texture(30)
        write_clip(short, [picture], (0,))
        write_clip(static, [picture] * 8, tuple(range(0, 1600, 200)))
        for clip in (short, static):
            output = self.root / clip.stem
            with (
                self.subTest(clip=clip.name),
                patch.object(pycolmap, "extract_features") as extract,
                self.assertRaisesRegex(RuntimeError, "too few distinct views"),
            ):
                multiview.reconstruct(
                    [clip], "object", "standard", output, lambda *_: None
                )
            extract.assert_not_called()
            receipt = json.loads((output / "video-sampling.json").read_text())
            self.assertEqual(receipt["frame_count"], 1)
            self.assertEqual(receipt["videos"][0]["filename"], clip.name)
            self.assertFalse((output / "scene.ply").exists())

    def test_mixed_media_stages_video_frames_and_original_photo_for_colmap(self):
        still = self.root / "still.png"
        Image.new("RGB", (72, 64), (28, 114, 166)).save(still)
        clip = self.root / "sweep.mp4"
        images = [texture(index) for index in range(len(VARIABLE_TIMESTAMPS))]
        write_clip(clip, images, VARIABLE_TIMESTAMPS)
        brush = self.root / "brush"
        brush.touch()
        output = self.root / "output"

        def inspect_staging(database, directory, **options):
            sizes = []
            for path in directory.glob("*.jpg"):
                with Image.open(path) as image:
                    self.assertEqual(image.mode, "RGB")
                    sizes.append(image.size)
            self.assertEqual(sizes.count((72, 64)), 1)
            self.assertGreaterEqual(sizes.count((160, 96)), 2)
            receipt = json.loads((output / "video-sampling.json").read_text())
            self.assertEqual(receipt["frame_count"], sizes.count((160, 96)))
            self.assertEqual(receipt["videos"][0]["filename"], clip.name)
            raise RuntimeError("registration reached")

        with (
            patch.object(multiview, "asset", return_value=brush),
            patch.object(pycolmap, "extract_features", side_effect=inspect_staging),
            self.assertRaisesRegex(RuntimeError, "registration reached"),
        ):
            multiview.reconstruct(
                [still, clip],
                "object",
                "standard",
                output,
                lambda *_: None,
            )
