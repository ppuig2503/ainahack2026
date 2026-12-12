"""Utilidades de los tests del estudio: vídeos y audios sintéticos con ffmpeg y la biblioteca estándar."""

from __future__ import annotations

import io
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import numpy as np

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def tone_wav(seconds: float, freq: float = 440.0, amp: float = 0.5, rate: int = 22050) -> bytes:
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def make_video(path: Path, seconds: float = 6.0, audio: bool = True, extra: list[str] | None = None) -> Path:
    """Vídeo de prueba (testsrc, con un contador que cambia cada fotograma) y, si se pide, un tono de 1 kHz."""
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"testsrc=duration={seconds}:size=160x120:rate=10"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=1000:duration={seconds}"]
    cmd += extra or ["-c:v", "libx264", "-pix_fmt", "yuv420p", *(["-c:a", "aac"] if audio else []), "-shortest"]
    subprocess.run([*cmd, str(path)], check=True, capture_output=True)
    return path


def probe(path: Path, entries: str = "format=duration") -> str:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", entries, "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def duration(path: Path) -> float:
    return float(probe(path, "format=duration"))


def audio_streams(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return len(out.stdout.split())


def pcm(path: Path, stream: int = 0, rate: int = 8000) -> np.ndarray:
    """Audio de una pista como float mono a `rate` Hz."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", f"0:a:{stream}", "-ac", "1",
                          "-ar", str(rate), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def rms(samples: np.ndarray, a: float, b: float, rate: int = 8000) -> float:
    chunk = samples[int(a * rate):int(b * rate)]
    return float(np.sqrt(np.mean(chunk ** 2))) if chunk.size else 0.0


def frame_gray(path: Path, t: float) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).astype(np.float32)


def frame_diff(path: Path, t1: float, t2: float) -> float:
    """Diferencia media (0-255) entre los fotogramas de dos instantes: ~0 si el vídeo está congelado."""
    a, b = frame_gray(path, t1), frame_gray(path, t2)
    return float(np.mean(np.abs(a - b)))


def tone_level(samples: np.ndarray, a: float, b: float, freq: float, rate: int = 8000) -> float:
    """Amplitud de la componente `freq` en [a, b] (proyección sobre seno y coseno): aísla un tono de la mezcla."""
    chunk = samples[int(a * rate):int(b * rate)]
    t = np.arange(chunk.size) / rate
    return float(2 * np.hypot(np.mean(chunk * np.sin(2 * np.pi * freq * t)), np.mean(chunk * np.cos(2 * np.pi * freq * t))))
