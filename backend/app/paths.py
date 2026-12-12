"""Rutas del estudio bajo CACHE_DIR, resueltas en el momento de usarlas (`config.settings`).

    <cache>/uploads/<id>.mp4        vídeo subido (lo ven /media/<id>/video.mp4 y el WS como fuente local)
    <cache>/studio/<id>/            proyecto: project.json, sheet.json, edited.json, original.json,
                                    speech.json, ed-<hash>.wav (voz de textos editados), exports/
"""

from __future__ import annotations

import re
from pathlib import Path

from . import config

ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,80}$")


def valid_id(video_id: str) -> bool:
    return bool(ID_RE.match(video_id)) and ".." not in video_id


def uploads_dir() -> Path:
    return config.settings.cache_dir / "uploads"


def studio_dir(video_id: str) -> Path:
    """Carpeta del proyecto. ValueError si el id no es seguro (nunca se une un id sin validar)."""
    if not valid_id(video_id):
        raise ValueError(f"id no válido: {video_id!r}")
    return config.settings.cache_dir / "studio" / video_id
