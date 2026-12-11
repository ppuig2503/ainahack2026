"""Prueba la descripción visual (T10) en 5 huecos de los vídeos de demo."""

from __future__ import annotations

from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import settings
from backend.app.pipeline.vision import Gap, Shot, describe, extract_frames

# Duraciones: merli ~56,7 s, pa_negre ~56,8 s. Planos aproximados.
CASES = [
    ("merli.mp4", Gap(start=3, end=8, shot=Shot(start=2, end=10), prev_shot=Shot(start=0, end=2))),
    ("merli.mp4", Gap(start=20, end=25, shot=Shot(start=18, end=28), prev_shot=Shot(start=10, end=18))),
    ("merli.mp4", Gap(start=40, end=46, shot=Shot(start=38, end=48), prev_shot=Shot(start=30, end=38))),
    ("pa_negre.mp4", Gap(start=5, end=10, shot=Shot(start=4, end=14), prev_shot=Shot(start=0, end=4))),
    ("pa_negre.mp4", Gap(start=30, end=36, shot=Shot(start=28, end=40), prev_shot=None)),
]


def main() -> int:
    if not settings.has_gemini_key:
        print("Falta GEMINI_API_KEY en .env")
        return 1
    failures = 0
    for name, gap in CASES:
        video = settings.videos_dir / name
        start = perf_counter()
        try:
            frames = extract_frames(video, gap)
            result = describe(gap, frames)
            print(f"[{name} {gap.start}-{gap.end}s] {perf_counter() - start:.1f}s")
            print(result.model_dump_json(indent=2))
        except Exception as exc:
            failures += 1
            print(f"[{name} {gap.start}-{gap.end}s] ERROR: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
