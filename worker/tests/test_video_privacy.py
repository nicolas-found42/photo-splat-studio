"""Check that media import cannot turn a local file into a network request."""

import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from splatstudio.video import sample_video


class VideoPrivacyTest(unittest.TestCase):
    def test_disguised_playlist_cannot_fetch_a_network_segment(self):
        attempted = threading.Event()

        class SegmentServer(BaseHTTPRequestHandler):
            def do_GET(self):
                attempted.set()
                self.send_error(404)

            def log_message(self, *_args):
                pass

        with (
            ThreadingHTTPServer(("127.0.0.1", 0), SegmentServer) as server,
            tempfile.TemporaryDirectory() as directory,
        ):
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            try:
                local = Path(directory)
                clip = local / "disguised.mp4"
                clip.write_text(
                    "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\n"
                    f"http://127.0.0.1:{server.server_port}/segment.ts\n#EXT-X-ENDLIST\n",
                    encoding="utf-8",
                )
                destination = local / "sampled"
                with self.assertRaisesRegex(RuntimeError, r"Could not read video disguised\.mp4"):
                    sample_video(clip, destination, limit=3, resolution=160)
                self.assertFalse(attempted.is_set(), "local import fetched a network segment")
                self.assertEqual(list(destination.iterdir()), [])
            finally:
                server.shutdown()
                thread.join(timeout=1)
