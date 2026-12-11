"""T14. Caché del manifiesto por vídeo.

Estructura en CACHE_DIR (servida en /media):

    <video_id>/manifest.json   el Manifest que devuelve POST /process
    <video_id>/meta.json       huella del vídeo, parámetros y latencias por paso
    <video_id>/ad1.wav ...     audios de las descripciones (/media/<video_id>/ad1.wav)

Un manifiesto vale mientras el vídeo no cambie (tamaño y fecha) y se haya
generado con los mismos parámetros (`params`: umbral, pasos simulados, etc.).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import settings
from .schemas import Manifest


def video_dir(video_id: str, cache_dir: Path | None = None) -> Path:
    return (cache_dir or settings.cache_dir) / video_id


def fingerprint(video_path: Path) -> dict[str, Any]:
    st = Path(video_path).stat()
    return {"size": st.st_size, "mtime": round(st.st_mtime, 3)}


def load(video_id: str, video_path: Path, params: dict[str, Any],
         cache_dir: Path | None = None) -> Manifest | None:
    """Manifest en caché si sigue siendo válido para este vídeo y estos parámetros."""
    d = video_dir(video_id, cache_dir)
    try:
        meta = json.loads((d / "meta.json").read_text())
        if meta.get("video") != fingerprint(video_path) or meta.get("params") != params:
            return None
        return Manifest.model_validate_json((d / "manifest.json").read_text())
    except (OSError, ValueError):
        return None


def save(manifest: Manifest, video_path: Path, params: dict[str, Any],
         timings: dict[str, Any], cache_dir: Path | None = None) -> Path:
    d = video_dir(manifest.video_id, cache_dir)
    d.mkdir(parents=True, exist_ok=True)
    out = d / "manifest.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(manifest.model_dump_json(indent=2))
    tmp.replace(out)
    meta = {"video": fingerprint(video_path), "params": params, "timings": timings}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return out
