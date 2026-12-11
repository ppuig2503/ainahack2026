"""Prueba la descripción visual (T10) sobre huecos reales de T9."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import settings
from backend.app.pipeline.gaps import find_gaps
from backend.app.pipeline.ingest import ingest
from backend.app.pipeline.vision import describe, extract_frames

VIDEOS = ("merli.mp4", "plats_bruts.mp4")
DEFAULT_MAX_GAPS = 3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("max_gaps", nargs="?", type=int, default=DEFAULT_MAX_GAPS,
                        help="huecos por vídeo (por defecto 3, los más largos)")
    args = parser.parse_args()
    if not settings.has_gemini_key:
        print("Falta GEMINI_API_KEY en .env")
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
        longest = sorted(gaps, key=lambda g: g.end - g.start, reverse=True)[:args.max_gaps]
        for gap in sorted(longest, key=lambda g: g.start):
            label = f"{name} {gap.start:.1f}-{gap.end:.1f}s shot#{gap.shot_index}"
            start = perf_counter()
            try:
                frames = extract_frames(video, gap)
                result = describe(gap, frames)
                print(f"[{label}] {perf_counter() - start:.1f}s")
                print(result.model_dump_json(indent=2))
            except Exception as exc:
                failures += 1
                print(f"[{label}] ERROR: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
