"""Genera las frases fijas de la extensión con la voz de Matxa (la misma que las descripciones).

    .venv/bin/python -m scripts.make_extension_prompts

Usa el TTS del backend (voz, TTS_BASE_SPEED, recorte de silencios y normalización a TTS_TARGET_LUFS),
y codifica a MP3 mono con ffmpeg. Solo escribe en extension/audio/.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile

from backend.app.pipeline.tts import _synth
from backend.app.config import TTS_BASE_SPEED

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "extension" / "audio"
BITRATE = "40k"
# nombre de fichero (sin extensión) -> frase. Las claves las usa extension/src/background.js.
PHRASES: dict[str, str] = {
    "on": "Audiodescripció activada",
    "off": "Audiodescripció desactivada",
    "noVideo": "No hi ha cap vídeo en aquesta pàgina",
}


def output_path(name: str) -> Path:
    return OUTPUT_DIR / f"{name}.mp3"


def encode_mp3(wav: bytes, destination: Path) -> None:
    with tempfile.NamedTemporaryFile(suffix=".wav") as source:
        source.write(wav)
        source.flush()
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", source.name, "-ac", "1",
                        "-b:a", BITRATE, str(destination)], check=True)


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in PHRASES.items():
        wav, duration = _synth(text, TTS_BASE_SPEED)
        encode_mp3(wav, output_path(name))
        print(f"{output_path(name).name}: {duration:.2f} s  {text}")


if __name__ == "__main__":
    main()
