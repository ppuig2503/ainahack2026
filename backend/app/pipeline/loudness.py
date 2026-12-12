"""Normalización de sonoridad de la voz (LUFS, ITU-R BS.1770) sin dependencias nuevas.

Matxa sale a unos -30 LUFS, muy por debajo del vídeo sobre el que suena. `normalize_wav` mide la
sonoridad integrada, aplica una ganancia hasta TTS_TARGET_LUFS (limitada a ±MAX_GAIN_DB) y limita el
pico verdadero aproximado a TTS_TRUE_PEAK_DB con un limitador suave. La duración no cambia.
"""

from __future__ import annotations

from io import BytesIO
import math
import wave

import numpy as np

from backend.app.config import TTS_TARGET_LUFS, TTS_TRUE_PEAK_DB

MAX_GAIN_DB = 20.0
ABSOLUTE_GATE_LUFS = -70.0
RELATIVE_GATE_LU = 10.0
BLOCK_SECONDS = 0.4
LIMITER_KNEE = 0.5  # amplitud (0-1) donde empieza el limitador suave


def _biquad_response(b: tuple[float, ...], a: tuple[float, ...], freqs: np.ndarray, rate: int) -> np.ndarray:
    z = np.exp(-1j * 2 * np.pi * freqs / rate)
    return (b[0] + b[1] * z + b[2] * z ** 2) / (a[0] + a[1] * z + a[2] * z ** 2)


def _k_weighting_response(freqs: np.ndarray, rate: int) -> np.ndarray:
    """Respuesta en frecuencia del filtro K (high-shelf + paso alto) para cualquier frecuencia de muestreo."""
    # etapa 1: estante de agudos
    f0, gain_db, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / rate)
    vh = 10 ** (gain_db / 20)
    vb = vh ** 0.499666774155
    a0 = 1 + k / q + k * k
    shelf_b = ((vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0)
    shelf_a = (1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)
    # etapa 2: paso alto
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / rate)
    a0 = 1 + k / q + k * k
    high_b, high_a = (1.0, -2.0, 1.0), (1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)
    return _biquad_response(shelf_b, shelf_a, freqs, rate) * _biquad_response(high_b, high_a, freqs, rate)


def measure_lufs(samples: np.ndarray, rate: int) -> float:
    """Sonoridad integrada (con puertas) de una señal mono float en [-1, 1]; -inf si es silencio."""
    if samples.size == 0 or not np.any(samples):
        return -math.inf
    spectrum = np.fft.rfft(samples)
    weighted = np.fft.irfft(spectrum * _k_weighting_response(np.fft.rfftfreq(samples.size, 1 / rate), rate),
                            n=samples.size)
    power = weighted ** 2
    block = int(BLOCK_SECONDS * rate)
    if power.size < block:  # clip muy corto: un solo bloque con todo
        means = np.array([power.mean()])
    else:
        step = block // 4
        starts = range(0, power.size - block + 1, step)
        means = np.array([power[s:s + block].mean() for s in starts])
    loudness = -0.691 + 10 * np.log10(np.maximum(means, 1e-12))
    kept = means[loudness > ABSOLUTE_GATE_LUFS]
    if kept.size == 0:
        return -math.inf
    relative = -0.691 + 10 * math.log10(kept.mean()) - RELATIVE_GATE_LU
    kept = means[loudness > max(relative, ABSOLUTE_GATE_LUFS)]
    return -0.691 + 10 * math.log10(kept.mean())


def _limit(samples: np.ndarray, ceiling: float) -> np.ndarray:
    """Limitador suave: por encima de LIMITER_KNEE comprime con tanh y nunca pasa de `ceiling`."""
    over = np.abs(samples) > LIMITER_KNEE
    if not over.any():
        return samples
    out = samples.copy()
    room = ceiling - LIMITER_KNEE
    magnitude = np.abs(samples[over])
    out[over] = np.sign(samples[over]) * (LIMITER_KNEE + room * np.tanh((magnitude - LIMITER_KNEE) / room))
    return out


def gain_for(lufs: float, target: float = TTS_TARGET_LUFS) -> float:
    """Ganancia lineal para llegar a `target`, limitada a ±MAX_GAIN_DB (1.0 si no hay señal)."""
    if not math.isfinite(lufs):
        return 1.0
    return 10 ** (max(-MAX_GAIN_DB, min(MAX_GAIN_DB, target - lufs)) / 20)


def normalize_samples(samples: np.ndarray, rate: int, target: float = TTS_TARGET_LUFS,
                      peak_db: float = TTS_TRUE_PEAK_DB) -> np.ndarray:
    """Mono float -> mono float a `target` LUFS con el pico bajo `peak_db`."""
    scaled = samples * gain_for(measure_lufs(samples, rate), target)
    return np.clip(_limit(scaled, 10 ** (peak_db / 20)), -1.0, 1.0)


def normalize_wav(data: bytes, target: float = TTS_TARGET_LUFS, peak_db: float = TTS_TRUE_PEAK_DB) -> bytes:
    """Normaliza un WAV PCM de 16 bits; cualquier otro formato se devuelve igual."""
    with wave.open(BytesIO(data), "rb") as wav:
        params = wav.getparams()
        raw = wav.readframes(wav.getnframes())
    if params.sampwidth != 2 or not raw:
        return data
    frames = np.frombuffer(raw, dtype="<i2").reshape(-1, params.nchannels).astype(np.float64) / 32768.0
    mono = frames.mean(axis=1)
    gain = gain_for(measure_lufs(mono, params.framerate), target)
    out = np.clip(_limit(frames * gain, 10 ** (peak_db / 20)), -1.0, 1.0)
    pcm = np.round(out * 32767).astype("<i2")
    buf = BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams(params)
        wav.writeframes(pcm.tobytes())
    return buf.getvalue()
