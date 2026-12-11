"""T9: detección de huecos (lógica pura + Silero-VAD con los vídeos de demo)."""

import importlib.util
import shutil
import unittest
from pathlib import Path

from backend.app.pipeline.gaps import gaps_from_speech
from backend.app.pipeline.ingest import Shot

VIDEOS = sorted(Path(__file__).resolve().parents[1].joinpath("data/videos").glob("*.mp4"))
SHOTS = [Shot(0.0, 3.0), Shot(3.0, 8.0), Shot(8.0, 9.0), Shot(9.0, 12.0)]


class GapLogicTests(unittest.TestCase):
    def test_gaps_between_speech(self):
        speech = [(0.5, 2.0), (6.5, 9.5)]
        gaps = gaps_from_speech(speech, SHOTS, 12.0, min_gap=2.0)
        self.assertEqual([(g.start, g.end) for g in gaps], [(2.0, 6.5), (9.5, 12.0)])
        self.assertEqual(gaps[0].shot, SHOTS[1])  # el que más se solapa
        self.assertEqual(gaps[0].prev_shot, SHOTS[0])
        self.assertEqual(gaps[1].shot_index, 3)

    def test_min_gap_is_configurable(self):
        speech = [(0.0, 1.0), (2.5, 4.0), (5.3, 12.0)]
        counts = [len(gaps_from_speech(speech, SHOTS, 12.0, g)) for g in (2.0, 1.5, 1.2)]
        self.assertEqual(counts, [0, 1, 2])

    def test_no_speech_means_one_gap_per_shot(self):
        gaps = gaps_from_speech([], SHOTS, 12.0, min_gap=2.0)
        self.assertEqual([g.shot for g in gaps], [SHOTS[0], SHOTS[1], SHOTS[3]])
        self.assertIsNone(gaps[0].prev_shot)

    def test_overlapping_speech(self):
        speech = [(1.0, 6.0), (4.0, 5.0)]  # el segundo tramo cae dentro del primero
        gaps = gaps_from_speech(speech, SHOTS, 12.0, min_gap=2.0)
        self.assertEqual([(g.start, g.end) for g in gaps], [(6.0, 12.0)])


@unittest.skipIf(
    shutil.which("ffmpeg") is None or not VIDEOS or importlib.util.find_spec("silero_vad") is None,
    "sin ffmpeg, sin vídeos o sin silero-vad",
)
class GapVideoTests(unittest.TestCase):
    def test_no_gap_overlaps_speech(self):
        from backend.app.pipeline.gaps import detect_speech
        from backend.app.pipeline.ingest import ingest

        for video in VIDEOS:
            with self.subTest(video=video.stem):
                res = ingest(video)
                speech = detect_speech(res.audio_path)
                for min_gap in (2.0, 1.5, 1.2):
                    for g in gaps_from_speech(speech, res.shots, res.duration, min_gap):
                        self.assertGreaterEqual(g.duration, min_gap - 0.01)
                        for a, b in speech:
                            self.assertTrue(g.end <= a + 1e-3 or g.start >= b - 1e-3)


if __name__ == "__main__":
    unittest.main()
