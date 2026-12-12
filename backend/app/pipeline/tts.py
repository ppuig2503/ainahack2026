"""T13. Voz con Matxa y ajuste de la duración al hueco.

    from backend.app.pipeline.tts import speak
    result = speak(sentence, gap.duration if mode == "duck" else None)

Sintetiza a TTS_BASE_SPEED, recorta silencios y mide. Si no cabe, sube el speed
(hasta TTS_MAX_SPEED); si aun así no cabe, acorta el texto con T12. Nunca se
corta el audio: si no cabe, se devuelve el mejor intento con fits=False.
"""

from __future__ import annotations

from io import BytesIO
import math
import re
import wave

import numpy as np
from num2words import num2words
from pydantic import BaseModel

from backend.app.clients import aina
from backend.app.config import (
    TTS_BASE_SPEED,
    TTS_MAX_SPEED,
    TTS_SILENCE_DB,
    TTS_SILENCE_PAD_MS,
    TTS_SPEED_STEP,
    WORDS_PER_SECOND,
)
from backend.app.pipeline import write
from backend.app.pipeline.loudness import normalize_wav

# Tolerancia para errores de coma flotante al comparar duraciones.
EPSILON = 1e-6


class AudioResult(BaseModel):
    audio: bytes
    duration: float
    speed: float
    text: str
    fits: bool


def numbers_to_words(text: str) -> str:
    """Sustituye cada secuencia de dígitos por su lectura en catalán."""
    return re.sub(r"\d+", lambda m: num2words(int(m.group()), lang="ca"), text)


def wav_duration(data: bytes) -> float:
    with wave.open(BytesIO(data), "rb") as wav:
        frames, rate = wav.getnframes(), wav.getframerate()
    if not frames or not rate:
        raise ValueError("El WAV está vacío")
    return frames / rate


def trim_silence(data: bytes, threshold_db: float = TTS_SILENCE_DB,
                 keep_ms: int = TTS_SILENCE_PAD_MS) -> bytes:
    """Quita el silencio inicial y final del WAV PCM, dejando `keep_ms` de margen."""
    with wave.open(BytesIO(data), "rb") as wav:
        params = wav.getparams()
        raw = wav.readframes(wav.getnframes())
    if params.sampwidth != 2:
        return data
    samples = np.frombuffer(raw, dtype="<i2").reshape(-1, params.nchannels)
    level = np.abs(samples.astype(np.float32)).max(axis=1) / 32768.0
    loud = np.flatnonzero(level > 10 ** (threshold_db / 20))
    if loud.size == 0:
        return data
    pad = int(params.framerate * keep_ms / 1000)
    start = max(0, int(loud[0]) - pad)
    end = min(len(samples), int(loud[-1]) + 1 + pad)
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams(params)
        wav.writeframes(samples[start:end].tobytes())
    return out.getvalue()


def _synth(text: str, speed: float) -> tuple[bytes, float]:
    audio = normalize_wav(trim_silence(aina.tts(numbers_to_words(text), speed=speed,
                                                response_format="wav")))
    return audio, wav_duration(audio)


def _fits(duration: float, max_seconds: float | None) -> bool:
    return max_seconds is None or duration <= max_seconds + EPSILON


def _speed_for(duration: float, max_seconds: float) -> float:
    """Speed para encajar `duration` en `max_seconds`, entre TTS_BASE_SPEED y TTS_MAX_SPEED."""
    steps = math.ceil(duration / max_seconds / TTS_SPEED_STEP - EPSILON)
    speed = min(steps * TTS_SPEED_STEP, TTS_MAX_SPEED)
    return round(max(speed, TTS_BASE_SPEED), 2)


def _attempt(text: str, max_seconds: float | None) -> AudioResult:
    """Sintetiza a TTS_BASE_SPEED y, si hace falta y es posible, una vez más acelerado."""
    audio, duration = _synth(text, TTS_BASE_SPEED)
    result = AudioResult(audio=audio, duration=duration, speed=TTS_BASE_SPEED, text=text,
                         fits=_fits(duration, max_seconds))
    if result.fits or duration / max_seconds > TTS_MAX_SPEED + EPSILON:
        return result
    speed = _speed_for(duration, max_seconds)
    audio, duration = _synth(text, speed)
    return AudioResult(audio=audio, duration=duration, speed=speed, text=text,
                       fits=_fits(duration, max_seconds))


def speak(text: str, max_seconds: float | None) -> AudioResult:
    first = _attempt(text, max_seconds)
    if first.fits:
        return first
    budget = max(1, math.floor(WORDS_PER_SECOND * TTS_MAX_SPEED * max_seconds))
    short = write.shorten(text, budget)
    if len(write.generic_people(short)) > len(write.generic_people(text)):
        # el acortado perdió la etiqueta o el nombre de alguien («L'home somriu»): mejor el original
        return first
    second = _attempt(short, max_seconds)
    if second.fits or second.duration < first.duration:
        return second
    return first
