"""Mide la velocidad de Matxa con diez frases de audiodescripción en catalán."""

from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from time import perf_counter
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.clients import aina
from backend.app.config import settings

PHRASES = (
    "Una dona obre la porta i entra a la sala.",
    "Un home amb una jaqueta fosca travessa el carrer.",
    "La noia deixa les claus damunt la taula de fusta.",
    "Dos infants corren pel jardí mentre cau la tarda.",
    "El cotxe s'atura davant d'una casa amb les finestres obertes.",
    "Una mà encén el llum i il·lumina l'habitació buida.",
    "El gos aixeca el cap i mira cap a la finestra.",
    "Una persona puja les escales carregant una capsa gran.",
    "La càmera mostra un vaixell que s'allunya de la costa.",
    "L'home somriu, tanca el llibre i surt de l'estança.",
)
SPEEDS = (1.0, 1.2)


def word_count(text: str) -> int:
    """Cuenta palabras separadas por espacios; conserva apóstrofos y guiones."""
    return sum(bool(re.search(r"\w", word, re.UNICODE)) for word in text.split())


def wav_duration(data: bytes) -> float:
    with wave.open(BytesIO(data), "rb") as wav:
        frames, rate = wav.getnframes(), wav.getframerate()
        if not frames or not rate:
            raise ValueError("El WAV está vacío")
        return frames / rate


def measure(voice: str) -> dict:
    rows = []
    for speed in SPEEDS:
        for index, phrase in enumerate(PHRASES, 1):
            start = perf_counter()
            data = aina.tts(phrase, voice=voice, speed=speed, response_format="wav")
            latency = perf_counter() - start
            duration = wav_duration(data)
            rows.append({"speed": speed, "index": index, "text": phrase,
                         "words": word_count(phrase), "duration_seconds": duration,
                         "words_per_second": word_count(phrase) / duration,
                         "latency_seconds": latency})
            print(f"speed={speed:.1f} frase={index:02} duración={duration:.2f} s "
                  f"velocidad={rows[-1]['words_per_second']:.2f} palabras/s", flush=True)
    summary = {}
    for speed in SPEEDS:
        samples = [row for row in rows if row["speed"] == speed]
        words = sum(row["words"] for row in samples)
        seconds = sum(row["duration_seconds"] for row in samples)
        summary[str(speed)] = {"words": words, "duration_seconds": seconds,
                               "words_per_second": words / seconds}
    return {"model": settings.aina_tts_model, "voice": voice,
            "samples": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", choices=[str(i) for i in range(8)], default=settings.aina_tts_voice)
    parser.add_argument("--output", type=Path, default=settings.cache_dir / "voice_rate.json")
    args = parser.parse_args()
    try:
        result = measure(args.voice)
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        print(f"Error al medir Matxa: {type(exc).__name__}" + (f" HTTP {status}" if status else ""), file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for speed, values in result["summary"].items():
        print(f"speed={speed}: {values['words_per_second']:.3f} palabras/s "
              f"({values['words']} palabras / {values['duration_seconds']:.2f} s)")
    print(f"Resultados: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
