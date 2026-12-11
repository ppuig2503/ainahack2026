"""T8: ingesta con los vídeos de demo (necesita ffmpeg y scenedetect; sin red)."""

import shutil
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.app.pipeline.ingest import ingest

VIDEOS = sorted(Path(__file__).resolve().parents[1].joinpath("data/videos").glob("*.mp4"))


@unittest.skipIf(shutil.which("ffmpeg") is None or not VIDEOS, "sin ffmpeg o sin vídeos")
class IngestTests(unittest.TestCase):
    def test_demo_videos(self):
        for video in VIDEOS:
            with self.subTest(video=video.stem), TemporaryDirectory() as tmp:
                res = ingest(video, cache_dir=Path(tmp))
                with wave.open(str(res.audio_path)) as w:
                    self.assertEqual((w.getframerate(), w.getnchannels()), (16_000, 1))
                    self.assertLess(abs(w.getnframes() / 16_000 - res.duration), 0.5)
                self.assertGreaterEqual(len(res.shots), 2)
                self.assertEqual(res.shots[0].start, 0.0)
                self.assertLess(abs(res.shots[-1].end - res.duration), 0.1)
                for a, b in zip(res.shots, res.shots[1:]):
                    self.assertEqual(a.end, b.start)
                    self.assertLess(a.start, a.end)


if __name__ == "__main__":
    unittest.main()
