"""API de Descriu (FastAPI).

Arranque:  uvicorn backend.app.main:app --reload

T4 deja /health y el servido estático del frontend; T14 añade /videos,
/process, /process/upload y /media/<id>/video.mp4.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import cache, config, paths, stream, studio_api
from .config import settings
from .pipeline.orchestrator import process
from .schemas import Manifest

log = logging.getLogger("descriu.api")
_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")
UPLOAD_OVERHEAD_BYTES = 256 * 1024  # cabeceras y campos del multipart

app = FastAPI(title="Descriu", version="0.1.0", description="Audiodescripción en catalán con AINA")

# El reproductor puede servirse desde otro puerto durante el desarrollo.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def limit_upload_size(request, call_next):
    """Rechaza la subida del estudio antes de leerla entera si declara más de lo permitido."""
    if request.method == "POST" and request.url.path == "/studio/upload":
        declared = request.headers.get("content-length")
        if declared is None or not declared.isdigit():
            return JSONResponse({"detail": "Falta la mida de la pujada."}, status_code=411)
        if int(declared) > settings.upload_max_bytes + UPLOAD_OVERHEAD_BYTES:
            return JSONResponse({"detail": f"El vídeo supera el límit de {settings.upload_max_mb:g} MB."},
                                status_code=413)
    return await call_next(request)


@app.get("/health")
def health() -> dict:
    """Estado del servicio. Nunca devuelve las claves, solo si están configuradas."""
    return {
        "status": "ok",
        "keys": {"aina": settings.has_aina_key, "gemini": settings.has_gemini_key},
        "models": {
            "vision": settings.gemini_model,
            "llm": settings.aina_llm_model,
            "decide": settings.aina_decide_model,
            "tts": settings.aina_tts_model,
            "asr": settings.aina_asr_model,
        },
    }


def uploads_dir() -> Path:
    return paths.uploads_dir()


def find_video(video_id: str) -> Path:
    """Ruta del vídeo de demo o subido; 404 si el id no es válido o no existe."""
    if _ID_RE.match(video_id) and ".." not in video_id:
        for d in (config.settings.videos_dir, uploads_dir()):
            path = d / f"{video_id}.mp4"
            if path.is_file():
                return path
    raise HTTPException(404, f"Vídeo no encontrado: {video_id}")


class ProcessRequest(BaseModel):
    video_id: str
    min_gap: float | None = None
    offline: bool = False
    force: bool = False


async def _process(path: Path, min_gap: float | None, offline: bool, force: bool) -> Manifest:
    kwargs = {"min_gap": min_gap} if min_gap is not None else {}
    try:
        return await process(path, offline=offline, force=force, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.exception("Error procesando %s", path.name)
        raise HTTPException(500, f"Error en el pipeline ({type(exc).__name__}): {exc}") from exc


@app.get("/videos")
def list_videos() -> list[dict]:
    """Vídeos de demo y si ya tienen manifiesto en la caché."""
    return [{"id": p.stem, "filename": p.name,
             "processed": (cache.video_dir(p.stem) / "manifest.json").is_file()}
            for p in sorted(settings.videos_dir.glob("*.mp4"))]


@app.post("/process", response_model=Manifest)
async def process_video(req: ProcessRequest) -> Manifest:
    return await _process(find_video(req.video_id), req.min_gap, req.offline, req.force)


@app.post("/process/upload", response_model=Manifest)
async def process_upload(file: UploadFile = File(...), min_gap: float | None = Form(None),
                         offline: bool = Form(False), force: bool = Form(False)) -> Manifest:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(file.filename or "video").stem).strip("_") or "video"
    dest = uploads_dir() / f"{stem}.mp4"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    return await _process(dest, min_gap, offline, force)


@app.get("/media/{video_id}/video.mp4")
def media_video(video_id: str) -> FileResponse:
    """Vídeo original; se declara antes del montaje /media para que tenga prioridad."""
    return FileResponse(find_video(video_id), media_type="video/mp4")


# WebSocket de streaming (fase 2) y estudio de creadores: antes de los montajes, o el de "/" los taparía.
app.include_router(stream.router)
app.include_router(studio_api.router)


@app.get("/estudi", include_in_schema=False)
def studio_page() -> FileResponse:
    """Página del estudio (HTML estático sin build)."""
    return FileResponse(settings.frontend_dir / "estudi.html", media_type="text/html")

@app.get("/accessibilitat", include_in_schema=False)
def accessibility_page() -> FileResponse:
    """Página de accesibilidad: atajos de teclado y consejos para lectores de pantalla."""
    return FileResponse(settings.frontend_dir / "accessibilitat.html", media_type="text/html")


# Audios y vídeos generados (T14 decide la estructura dentro de la caché).
settings.cache_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.cache_dir), name="media")

# Vídeos de demo originales para el reproductor (T15). T14 puede moverlos bajo /media.
if settings.videos_dir.is_dir():
    app.mount("/demo-videos", StaticFiles(directory=settings.videos_dir), name="demo-videos")

# Frontend estático (T15). Se monta al final para no tapar las rutas de la API.
if settings.frontend_dir.is_dir():
    app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")
