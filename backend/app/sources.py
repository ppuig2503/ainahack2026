"""Resuelve `{source, id}` a un MP4 local listo para el pipeline.

Fuentes: `local` (data/videos/<id>.mp4) y `youtube` (descarga con yt-dlp, solo
ids de la allowlist). Los errores llevan un `message` en catalán apto para el
usuario; el detalle interno (rutas, stderr de yt-dlp) va en `detail` y solo se
registra en el log.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .config import settings
from .pipeline.ingest import probe_duration

log = logging.getLogger(__name__)
_builtin_id = id  # `id` se sombrea en los parámetros de las funciones

# Mismo patrón que main.find_video (admite puntos, pero no "..").
_LOCAL_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
# Valor especial de YT_ALLOWLIST: permite cualquier vídeo (solo para demos locales).
ALLOW_ANY = "*"
# YouTube ya casi no ofrece MP4 con audio: vídeo H.264 <=360p + audio m4a, unidos por ffmpeg.
_YT_FORMAT = ("bv*[height<=360][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=360]+ba"
              "/b[height<=360]/b")
_JS_RUNTIMES = {"deno": {}, "node": {}}


@dataclass(frozen=True)
class VideoInfo:
    video_id: str
    path: Path
    duration: float
    title: str | None


class SourceError(Exception):
    code: str = "source_error"
    retryable: bool = False
    message: str = "Error en obtenir el vídeo"

    def __init__(self, detail: str = ""):
        super().__init__(self.message)
        # Solo para logs: nunca se envía al cliente.
        self.detail = detail


class VideoNotAllowed(SourceError):
    code = "video_not_allowed"
    retryable = False
    message = "Aquest vídeo no està a la llista permesa"


class VideoTooLong(SourceError):
    code = "video_too_long"
    retryable = False
    message = "El vídeo és massa llarg"


class VideoUnavailable(SourceError):
    code = "video_unavailable"
    retryable = True
    message = "No s'ha pogut obtenir el vídeo"


def _yt_metadata(video_id: str) -> dict:
    """Metadatos de YouTube sin descargar (síncrono)."""
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": _JS_RUNTIMES}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    return {"duration": info.get("duration"), "title": info.get("title")}


def _yt_download(video_id: str, dest: Path) -> None:
    """Descarga a un nombre temporal y renombra atómicamente a `dest` (síncrono)."""
    import yt_dlp

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.part.mp4")
    tmp.unlink(missing_ok=True)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        # La red puede ir lenta: más margen y reintentos antes de dar el vídeo por no disponible.
        "socket_timeout": 60,
        "retries": 10,
        "fragment_retries": 10,
        "format": _YT_FORMAT,
        "merge_output_format": "mp4",
        "outtmpl": str(tmp),
        "noplaylist": True,
        "js_runtimes": _JS_RUNTIMES,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
        if not tmp.exists():
            raise RuntimeError("yt-dlp no ha generat cap fitxer")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


async def _resolve_local(id: str) -> VideoInfo:
    if not _LOCAL_ID_RE.match(id) or ".." in id:
        raise VideoUnavailable(f"id local no válido: {id!r}")
    path = settings.videos_dir / f"{id}.mp4"
    if not path.is_file():  # vídeo subido en el estudio
        path = settings.cache_dir / "uploads" / f"{id}.mp4"
    if not path.is_file():
        raise VideoUnavailable(f"no existe {path}")
    try:
        duration = await asyncio.to_thread(probe_duration, path)
    except Exception as e:  # ffprobe falla o salida no numérica
        raise VideoUnavailable(f"ffprobe: {e}") from e
    return VideoInfo(video_id=id, path=path, duration=float(duration), title=None)


# Resoluciones en curso por (loop, id): dos llamadas simultáneas comparten una.
_inflight: dict[tuple[int, str], asyncio.Future] = {}


async def _do_youtube(id: str) -> VideoInfo:
    try:
        meta = await asyncio.to_thread(_yt_metadata, id)
        duration = float(meta["duration"])
    except Exception as e:
        raise VideoUnavailable(f"metadatos yt-dlp: {e}") from e
    if duration > settings.yt_max_seconds:
        raise VideoTooLong(f"{duration}s > {settings.yt_max_seconds}s")
    dest = settings.cache_dir / "yt" / f"{id}.mp4"
    if not dest.exists():
        try:
            await asyncio.to_thread(_yt_download, id, dest)
        except Exception as e:
            raise VideoUnavailable(f"descarga yt-dlp: {e}") from e
    return VideoInfo(video_id=f"yt-{id}", path=dest, duration=duration, title=meta.get("title"))


def allowed(video_id: str) -> bool:
    """True si el id está en `YT_ALLOWLIST` o si la lista contiene `*` (cualquier vídeo)."""
    return ALLOW_ANY in settings.yt_allowlist or video_id in settings.yt_allowlist


async def _resolve_youtube(id: str) -> VideoInfo:
    if not _YT_ID_RE.match(id) or not allowed(id):
        raise VideoNotAllowed(f"id no permitido: {id!r}")
    key = (_builtin_id(asyncio.get_running_loop()), id)
    fut = _inflight.get(key)
    if fut is None:
        fut = asyncio.ensure_future(_do_youtube(id))
        _inflight[key] = fut
        fut.add_done_callback(lambda _f, k=key: _inflight.pop(k, None))
    # shield: si un llamador se cancela no se aborta la descarga de los demás
    return await asyncio.shield(fut)


async def resolve(source: str, id: str) -> VideoInfo:
    """Convierte `{source, id}` en un `VideoInfo`. `source` desconocida -> ValueError."""
    try:
        if source == "local":
            return await _resolve_local(id)
        if source == "youtube":
            return await _resolve_youtube(id)
    except SourceError as e:
        log.warning("resolve(%s, %s) falló [%s]: %s", source, id, e.code, e.detail)
        raise
    raise ValueError(f"source desconocida: {source!r}")
