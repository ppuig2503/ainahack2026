"""Comprueba los cinco modelos del MVP. Ejecutar desde la raíz del proyecto."""

from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import sys
from time import perf_counter
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from backend.app.clients import aina, gemini
from backend.app.config import settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", type=Path, help="WAV en catalán para Whisper (por defecto, usa Matxa)")
    parser.add_argument("--output", type=Path, default=settings.cache_dir / "smoke_test.wav",
                        help="Ruta del WAV generado por Matxa")
    args = parser.parse_args()
    failures = 0

    def run(name, operation):
        nonlocal failures
        start = perf_counter()
        try:
            operation()
        except Exception as exc:
            failures += 1
            # Avoid printing provider response bodies, which may contain sensitive input.
            status = getattr(exc, "status_code", None)
            if status is None and getattr(exc, "response", None) is not None:
                status = exc.response.status_code
            detail = f" HTTP {status}" if status else ""
            print(f"ERROR {name}: {type(exc).__name__}{detail} ({perf_counter() - start:.2f} s)", flush=True)
        else:
            print(f"OK {name}: {perf_counter() - start:.2f} s", flush=True)

    def check_alia():
        aina.chat([{"role": "user", "content": "Quina és la capital de Catalunya? Respon breument."}], max_tokens=128)

    def check_decide():
        answers = aina.decide("Una persona obre una porta.", {
            "aporta": {"type": "noul", "instructions": "L'estat descriu una acció visual?"},
        })
        answer = answers["aporta"]
        if not all(key in answer for key in ("choice", "confidence", "decided")):
            raise ValueError("Respuesta incompleta")

    def check_decide_chat():
        response = aina.get_client().chat.completions.create(
            model=settings.aina_decide_model,
            messages=[{"role": "user", "content": (
                "Text: El fanal del carrer Major no funciona.\n"
                "Pregunta: Quin servei ho ha de tractar?\n"
                "Opcions: Enllumenat; Neteja; Obres"
            )}],
        )
        if not response.choices[0].message.content:
            raise ValueError("Respuesta vacía")

    def check_tts():
        data = aina.tts("Bon dia! Una persona obre la porta i entra a la sala.")
        with wave.open(BytesIO(data), "rb") as wav:
            if not wav.getnframes():
                raise ValueError("WAV vacío")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(data)

    def check_whisper():
        aina.transcribe(args.audio or args.output)

    def check_gemini():
        image = Image.new("RGB", (256, 256), "white")
        ImageDraw.Draw(image).rectangle((48, 48, 208, 208), fill="red")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        gemini.describe_images([buffer.getvalue()], "Describe brevemente lo que se ve en la imagen.")

    # Do not let a WAV left by an earlier run mask a failed Matxa call.
    run("alia-40b", check_alia)
    before_decide = failures
    run("catdecide-1", check_decide)
    if failures != before_decide:
        print("Diagnóstico: probando la interfaz de chat de CatDecide", flush=True)
        run("catdecide-1 chat (solo diagnóstico)", check_decide_chat)
    before_tts = failures
    run("matxa-tts-ca", check_tts)
    tts_ok = failures == before_tts
    if args.audio or tts_ok:
        run("whisper-large-v3-ca", check_whisper)
    else:
        def missing_audio():
            raise RuntimeError("Matxa falló; proporciona --audio para probar Whisper")
        run("whisper-large-v3-ca", missing_audio)
    run("Gemini", check_gemini)
    if tts_ok:
        print(f"WAV: {args.output}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
