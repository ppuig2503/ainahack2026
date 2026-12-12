"""Pasos simulados del pipeline (T14).

STUB: se sustituye por T12 (write/shorten) y T13 (speak) cuando existan.
`vision_stub` y `decide_stub` sirven para ejecuciones sin red (--offline) y
como respaldo cuando un paso real falla.
"""

from __future__ import annotations

import io
import logging
import wave
from dataclasses import dataclass

from ..config import WORDS_PER_SECOND, settings
from .decide import Decision, PrevDescription
from .gaps import Gap
from .vision import VisionResult

log = logging.getLogger("descriu.pipeline")
SAMPLE_RATE = 16_000


@dataclass
class AudioResult:
    """Salida de `speak`. T13 debe devolver esta forma (o algo con `.audio` y `.duration`).

    audio: WAV en bytes; duration: segundos; speed: velocidad usada en Matxa;
    text: texto finalmente locutado (puede estar acortado).
    """

    audio: bytes
    duration: float
    speed: float = 1.0
    text: str = ""


def _truncate(text: str, budget_words: int) -> str:
    words = text.split()
    return " ".join(words[: max(3, int(budget_words))])


def write(vision: VisionResult, decision: Decision, budget_words: int, names: tuple[str, ...] = ()) -> str:
    """STUB: se sustituye por T12. Sin red: texto en pantalla o descripción, recortado."""
    text = vision.on_screen_text if decision.tipo == "text" and vision.on_screen_text.strip() else vision.description
    return _truncate(text, budget_words)


def shorten(text: str, budget_words: int) -> str:
    """STUB: se sustituye por T12. Recorta palabras."""
    return _truncate(text, budget_words)


def silent_wav(seconds: float, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def wav_duration(data: bytes) -> float:
    import soundfile as sf

    info = sf.info(io.BytesIO(data))
    return info.frames / info.samplerate


def speak(text: str, max_seconds: float | None, network: bool = True) -> AudioResult:
    """STUB: se sustituye por T13. Matxa una vez si hay clave (y `network`); si no, silencio."""
    if network and settings.has_aina_key:
        try:
            from ..clients import aina

            from .loudness import normalize_wav

            audio = normalize_wav(aina.tts(text))
            return AudioResult(audio, wav_duration(audio), 1.0, text)
        except Exception as exc:  # noqa: BLE001 - el stub nunca debe tumbar el pipeline
            log.warning("speak (stub): Matxa falló, se usa silencio: %s", exc)
    seconds = max(0.5, len(text.split()) / WORDS_PER_SECOND)
    if max_seconds is not None:
        seconds = max(0.5, min(max_seconds, seconds))
    return AudioResult(silent_wav(seconds), seconds, 1.0, text)


def vision_stub(gap: Gap) -> VisionResult:
    """Descripción de relleno para ejecuciones sin Gemini o si falla."""
    return VisionResult(description=f"Pla {gap.shot_index}: descripció pendent.")


def decide_stub(gap: Gap, vision: VisionResult, context: str = "",
                prev: PrevDescription | None = None) -> Decision:
    """Decisión por defecto: describir, pero marcado para revisión."""
    return Decision(describe=True, review=True, mode="duck", confidence=0.5, importance=1, tipo="res")
