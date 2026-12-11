"""Prueba la decisión (T11) con CatDecide sobre huecos reales de T9 y descripciones de T10."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.clients import aina
from backend.app.config import settings
from backend.app.pipeline import decide as decide_mod
from backend.app.pipeline.decide import PrevDescription
from backend.app.pipeline.gaps import find_gaps
from backend.app.pipeline.ingest import ingest
from backend.app.pipeline.vision import describe, extract_frames

VIDEOS = ("merli.mp4", "plats_bruts.mp4")
DEFAULT_MAX_GAPS = 3


def _process_gap(name, video, gap, prev):
    """Describe y decide un hueco; devuelve la nueva `prev`."""
    frames = extract_frames(video, gap)
    vision = describe(gap, frames)
    print(f"[{name} {gap.start:.1f}-{gap.end:.1f}s shot#{gap.shot_index}]")
    print("  visión:", vision.model_dump_json())
    start = perf_counter()
    state = decide_mod.build_state(gap, vision, "", prev)
    answers = aina.decide(state, decide_mod.QUESTIONS)
    latency = perf_counter() - start
    for key, ans in answers.items():
        print(f"  {key}: choice={ans['choice']} conf={ans['confidence']:.2f} decided={ans['decided']}")
    decision = decide_mod.apply_rules(answers, gap, prev)
    print("  decisión:", decision.model_dump_json(), f"({latency:.1f}s)")
    return PrevDescription(text=vision.description, end=gap.end)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("max_gaps", nargs="?", type=int, default=DEFAULT_MAX_GAPS,
                        help="huecos por vídeo (por defecto 3, los más largos)")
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
                prev = _process_gap(name, video, gap, prev)
            except Exception as exc:
                failures += 1
                print(f"[{name} {gap.start:.1f}s] ERROR: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
