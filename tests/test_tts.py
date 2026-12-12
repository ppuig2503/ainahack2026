"""T13: voz y ajuste de duración (sin red)."""

from io import BytesIO
import unittest
from unittest import mock
import wave

import numpy as np

from backend.app.pipeline import tts as tts_mod

RATE = 16000


def make_wav(speech=2.0, silence=0.5) -> bytes:
    """WAV con `speech` s de seno entre dos silencios de `silence` s."""
    t = np.arange(int(RATE * speech)) / RATE
    tone = (0.5 * 32767 * np.sin(2 * np.pi * 220 * t)).astype("<i2")
    pad = np.zeros(int(RATE * silence), dtype="<i2")
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(np.concatenate([pad, tone, pad]).tobytes())
    return out.getvalue()


class TrimTests(unittest.TestCase):
    def test_trim_silence_shortens_padded_wav(self):
        data = make_wav(2.0, 0.5)
        trimmed = tts_mod.trim_silence(data)
        self.assertAlmostEqual(tts_mod.wav_duration(data), 3.0, places=2)
        self.assertAlmostEqual(tts_mod.wav_duration(trimmed), 2.1, places=1)


class NumbersTests(unittest.TestCase):
    def test_numbers_to_words(self):
        self.assertEqual(tts_mod.numbers_to_words("7"), "set")
        self.assertEqual(tts_mod.numbers_to_words("21"), "vint-i-un")
        self.assertEqual(tts_mod.numbers_to_words("any 1945"),
                         "any mil nou-cents quaranta-cinc")


class SpeakTests(unittest.TestCase):
    def test_fits_at_base_speed(self):
        with mock.patch.object(tts_mod.aina, "tts", return_value=make_wav(2.0, 0.0)) as m:
            res = tts_mod.speak("Hola", 3.0)
        self.assertTrue(res.fits)
        self.assertEqual(res.speed, 1.4)
        self.assertEqual(m.call_count, 1)

    def test_pause_is_single_call(self):
        with mock.patch.object(tts_mod.aina, "tts", return_value=make_wav(9.0)) as m:
            res = tts_mod.speak("Hola", None)
        self.assertTrue(res.fits)
        self.assertEqual(m.call_count, 1)

    def test_raises_speed_once(self):
        waves = [make_wav(3.3, 0.0), make_wav(3.0, 0.0)]
        with mock.patch.object(tts_mod.aina, "tts", side_effect=waves) as m:
            res = tts_mod.speak("Hola", 3.0)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(m.call_args.kwargs["speed"], 1.4)
        self.assertTrue(res.fits)
        self.assertEqual(res.speed, 1.4)

    def test_shortens_when_speed_is_not_enough(self):
        waves = [make_wav(5.0, 0.0), make_wav(2.5, 0.0)]
        with mock.patch.object(tts_mod.aina, "tts", side_effect=waves), \
                mock.patch.object(tts_mod.write, "shorten", return_value="Curta") as sh:
            res = tts_mod.speak("Text llarg", 3.0)
        sh.assert_called_once()
        self.assertEqual(res.text, "Curta")
        self.assertTrue(res.fits)

    def test_still_too_long_is_not_fit(self):
        waves = [make_wav(5.0, 0.0), make_wav(4.0, 0.0), make_wav(4.0, 0.0)]
        with mock.patch.object(tts_mod.aina, "tts", side_effect=waves), \
                mock.patch.object(tts_mod.write, "shorten", return_value="Curta"):
            res = tts_mod.speak("Text llarg", 3.0)
        self.assertFalse(res.fits)
        self.assertAlmostEqual(res.duration, 4.0, places=1)


if __name__ == "__main__":
    unittest.main()
