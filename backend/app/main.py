"""API de Descriu (FastAPI).

Arranque:  uvicorn backend.app.main:app --reload

T4 deja /health y el servido estático del frontend. Las rutas /process,
/videos y /media las completa T14.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import settings

app = FastAPI(title="Descriu", version="0.1.0", description="Audiodescripción en catalán con AINA")

# El reproductor puede servirse desde otro puerto durante el desarrollo.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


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


# Audios y vídeos generados (T14 decide la estructura dentro de la caché).
settings.cache_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.cache_dir), name="media")

# Vídeos de demo originales para el reproductor (T15). T14 puede moverlos bajo /media.
if settings.videos_dir.is_dir():
    app.mount("/demo-videos", StaticFiles(directory=settings.videos_dir), name="demo-videos")

# Frontend estático (T15). Se monta al final para no tapar las rutas de la API.
if settings.frontend_dir.is_dir():
    app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")
