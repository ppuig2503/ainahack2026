"""Prueba la voz (T13) con Matxa sobre huecos reales: cadena completa hasta el WAV."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import settings
from backend.app.pipeline import decide as decide_mod
from backend.app.pipeline.decide import Decision, PrevDescription
from backend.app.pipeline.gaps import find_gaps
from backend.app.pipeline.ingest import ingest
from backend.app.pipeline.tts import speak
from backend.app.pipeline.vision import describe, extract_frames
from backend.app.pipeline.write import budget_words, write

VIDEOS = ("merli.mp4", "plats_bruts.mp4")
DEFAULT_MAX_GAPS = 3
OUT_DIR = settings.cache_dir / "try_tts"


def _process_gap(name, video, gap, prev, force_text=False):
    """Describe, decide, redacta y locuta un hueco; devuelve la nueva `prev`."""
    vision = describe(gap, extract_frames(video, gap))
    decision = decide_mod.decide(gap, vision, "", prev)
    print(f"[{name} {gap.start:.1f}-{gap.end:.1f}s] mode={decision.mode} "
          f"describe={decision.describe} tipo={decision.tipo}")
    if force_text and vision.on_screen_text and not (
            decision.describe and decision.tipo == "text"):
        decision = Decision(describe=True, review=False, mode=decision.mode,
                            confidence=decision.confidence,
                            importance=decision.importance, tipo="text")
        print(f"  FORZADO: describe=True tipo=text ({vision.on_screen_text!r})")
    if not decision.describe:
        return prev
    sentence = write(vision, decision, budget_words(gap, decision.mode))
    if not sentence.strip():
        print("  skipped: text without content")
        return prev
    max_seconds = gap.duration if decision.mode == "duck" else None
    result = speak(sentence, max_seconds)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{Path(name).stem}_{gap.start:.0f}s.wav"
    path.write_bytes(result.audio)
    print("  CA:", result.text)
    limit = f"{gap.duration:.1f}s" if max_seconds is not None else "pausa"
    print(f"  audio={result.duration:.2f}s hueco={limit} speed={result.speed} "
          f"fits={result.fits} -> {path}")
    return PrevDescription(text=vision.description, end=gap.end)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("max_gaps", nargs="?", type=int, default=DEFAULT_MAX_GAPS,
                        help="huecos por vídeo (por defecto 3, los más largos)")
    parser.add_argument("--force-text", action="store_true",
                        help="fuerza describe/tipo=text en huecos con texto en pantalla")
    args = parser.parse_args()
    if not settings.has_aina_key or not settings.has_gemini_key:
        print("Falta la clave de AINA (AINA_API_KEY/HELMCODE_API_KEY) o GEMINI_API_KEY en .env")
        return 1
    failures = 0
    for name in VIDEOS:
        video = settings.videos_dir / name
        try:
            res = ingest(video)
            gaps = find_gaps(res.audio_path, res.shots)
        except Exception as exc:
            failures += 1
            print(f"[{name}] ERROR en ingesta/huecos: {exc}")
            continue
        longest = sorted(gaps, key=lambda g: g.duration, reverse=True)[:args.max_gaps]
        prev = None
        for gap in sorted(longest, key=lambda g: g.start):
            try:
                prev = _process_gap(name, video, gap, prev, args.force_text)
            except Exception as exc:
                failures += 1
                print(f"[{name} {gap.start:.1f}s] ERROR: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
