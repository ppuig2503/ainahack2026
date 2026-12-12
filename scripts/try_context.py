"""Prueba la ficha de contexto: imprime metadatos y ficha de un vídeo.

    .venv/bin/python scripts/try_context.py <id_youtube_11_chars | ruta/local.mp4> [--no-gemini]

Con id de YouTube solo hacen falta metadatos (sin claves); la ficha con Gemini necesita GEMINI_API_KEY
y descargar el vídeo (usa el de la caché `data/cache/yt/<id>.mp4` si existe).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import sources  # noqa: E402
from backend.app.config import settings  # noqa: E402
from backend.app.pipeline import context as ctx  # noqa: E402
from backend.app.pipeline.ingest import probe_duration  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("video")
    p.add_argument("--no-gemini", action="store_true", help="solo metadatos")
    a = p.parse_args()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", a.video) and not Path(a.video).exists():
        vid, path = f"yt-{a.video}", settings.cache_dir / "yt" / f"{a.video}.mp4"
        print("== metadatos ==")
        meta = ctx.fetch_youtube_metadata(a.video)
        print(json.dumps({**meta, "subtitles_text": meta["subtitles_text"][:300]}, ensure_ascii=False, indent=2))
        if not path.exists() and not a.no_gemini:
            import asyncio
            path = asyncio.run(sources.resolve("youtube", a.video)).path
    else:
        path = Path(a.video)
        vid = path.stem
    if a.no_gemini:
        return
    sheet = ctx.load_or_build_sheet(vid, path, probe_duration(path), use_gemini=True)
    print("== ficha ==")
    print(sheet.model_dump_json(indent=2) if sheet else "(sin ficha)")
    print("== vision_hint ==\n" + ctx.vision_hint(sheet))
    print("== writer_names ==", ctx.writer_names(sheet))


if __name__ == "__main__":
    main()
