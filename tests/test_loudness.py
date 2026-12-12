"""Normalización de sonoridad de la voz (sin red)."""

from io import BytesIO
import math
import unittest
from unittest import mock
import wave

import numpy as np

from backend.app import config
from backend.app.pipeline import loudness, tts as tts_mod

RATE = 22050


def speechlike(seconds=3.0, amplitude=0.03) -> np.ndarray:
    """Señal con envolvente tipo habla (tonos modulados), muy baja."""
    t = np.arange(int(RATE * seconds)) / RATE
    env = 0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)
    return amplitude * env * (np.sin(2 * np.pi * 200 * t) + 0.5 * np.sin(2 * np.pi * 1200 * t))


def to_wav(samples: np.ndarray) -> bytes:
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(np.round(samples * 32767).astype("<i2").tobytes())
    return out.getvalue()


def read(data: bytes) -> np.ndarray:
    with wave.open(BytesIO(data), "rb") as wav:
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float64) / 32768.0


class NormalizeTests(unittest.TestCase):
    def test_quiet_input_reaches_target(self):
        quiet = speechlike()
        self.assertLess(loudness.measure_lufs(quiet, RATE), -28)
        out = read(loudness.normalize_wav(to_wav(quiet)))
        self.assertAlmostEqual(loudness.measure_lufs(out, RATE), config.TTS_TARGET_LUFS, delta=1.5)

    def test_peak_below_ceiling_and_duration_kept(self):
        data = to_wav(speechlike(amplitude=0.4))
        out = loudness.normalize_wav(data)
        self.assertLessEqual(np.abs(read(out)).max(), 10 ** (config.TTS_TRUE_PEAK_DB / 20) + 1e-3)
        self.assertEqual(len(read(out)), len(read(data)))

    def test_gain_is_capped(self):
        self.assertAlmostEqual(loudness.gain_for(-80.0), 10 ** (loudness.MAX_GAIN_DB / 20))
        self.assertEqual(loudness.gain_for(-math.inf), 1.0)
        tiny = to_wav(speechlike(0.2, amplitude=0.0005))
        out = read(loudness.normalize_wav(tiny))
        self.assertLess(np.abs(out).max(), 0.2)  # no se dispara
        self.assertTrue(np.all(np.isfinite(out)))

    def test_silence_untouched(self):
        silence = to_wav(np.zeros(RATE))
        self.assertEqual(read(loudness.normalize_wav(silence)).max(), 0.0)

    def test_synth_applies_normalization(self):
        with mock.patch.object(tts_mod.aina, "tts", return_value=to_wav(speechlike())):
            res = tts_mod.speak("Hola", None)
        self.assertAlmostEqual(loudness.measure_lufs(read(res.audio), RATE), config.TTS_TARGET_LUFS, delta=1.5)


class CacheKeyTests(unittest.TestCase):
    def test_studio_key_depends_on_target(self):
        from backend.app import studio

        names = []
        for target in (-16.0, -20.0):
            with mock.patch.object(config, "TTS_TARGET_LUFS", target), \
                 mock.patch.object(studio.paths, "studio_dir", return_value=__import__("pathlib").Path("/private/tmp/claude-501/s/880269270379/scratchpad/studio_key")):
                names.append(studio.store_synthesis("v", "hola", to_wav(speechlike(0.5)))[0])
        self.assertNotEqual(names[0], names[1])

    def test_manifest_params_include_target(self):
        import inspect
        from backend.app.pipeline import orchestrator

        self.assertIn('"tts_lufs": config.TTS_TARGET_LUFS', inspect.getsource(orchestrator.build_manifest
                      if hasattr(orchestrator, "build_manifest") else orchestrator))
