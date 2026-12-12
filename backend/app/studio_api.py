"""Rutas del estudio de creadores (`/studio/...`): subida, manifiesto editado, voz y exportaciones.

Las rutas del disco no se exponen: los clientes solo ven ids de proyecto y URLs. Los errores van como
`{"detail": "<mensaje en català>"}`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
from typing import Callable, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import config, export, paths, studio
from .clients.aina import MissingAinaKeyError
from .studio import EditedManifest, ManifestIn, Project, StudioError

log = logging.getLogger("descriu.studio")
router = APIRouter(prefix="/studio", tags=["studio"])

UPLOAD_CHUNK = 1024 * 1024
PROFILE_INFO = [
    {"id": "brief", "label": "Breu",
     "description": "Només atenua el so del vídeo, mai el pausa. Descriu només el que és important."},
    {"id": "extended", "label": "Extensa",
     "description": "Pot pausar el vídeo, també per a frases curtes. Descriu més coses."},
]


def _fail(exc: StudioError | export.ExportError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


def _project(video_id: str) -> Project:
    project = studio.load_project(video_id)
    if project is None:
        raise HTTPException(404, "No s'ha trobat el projecte.")
    return project


class StudioConfig(BaseModel):
    max_upload_mb: float
    max_upload_seconds: float
    extensions: list[str]
    context_max_chars: int
    profiles: list[dict]


@router.get("/config", response_model=StudioConfig)
def studio_config() -> StudioConfig:
    s = config.settings
    return StudioConfig(max_upload_mb=s.upload_max_mb, max_upload_seconds=s.upload_max_seconds,
                        extensions=sorted(studio.EXTENSIONS), context_max_chars=studio.CONTEXT_MAX_CHARS,
                        profiles=PROFILE_INFO)


# --- subida --------------------------------------------------------------------------------------------------

def probe(path) -> float:
    """Duración del vídeo; StudioError 415 si ffprobe no lo reconoce o no tiene imagen."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                              "-of", "default=noprint_wrappers=1", str(path)],
                             capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        lines = out.stdout.split()
        duration = float(next(x.split("=", 1)[1] for x in lines if x.startswith("duration=")))
    except (subprocess.SubprocessError, OSError, StopIteration, ValueError) as exc:
        raise StudioError("No s'ha pogut llegir el vídeo: el fitxer sembla malmès.", 415) from exc
    if "codec_type=video" not in lines or duration <= 0:
        raise StudioError("El fitxer no conté imatge de vídeo.", 415)
    return duration


def to_mp4(src, dest) -> None:
    """MOV/WebM -> MP4 (H.264 + AAC) que entén tant el navegador com el motor."""
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError) as exc:
        raise StudioError("No s'ha pogut convertir el vídeo.", 500) from exc
    if proc.returncode != 0:
        log.error("conversión a mp4 falló: %s", proc.stderr.strip()[-500:])
        raise StudioError("No s'ha pogut convertir el vídeo.", 415)


async def _receive(file: UploadFile, ext: str, raw) -> int:
    """Copia la subida a `raw` por trozos con tope de tamaño y comprobando que el contenido es un vídeo."""
    limit = config.settings.upload_max_bytes
    size = 0
    with raw.open("wb") as out:
        while chunk := await file.read(UPLOAD_CHUNK):
            if size == 0:
                expected = "webm" if ext == ".webm" else "mp4"
                if studio.sniff_container(chunk[:16]) != expected:
                    raise StudioError("El contingut del fitxer no coincideix amb un vídeo MP4, MOV o WebM.", 415)
            size += len(chunk)
            if size > limit:
                raise StudioError(f"El vídeo supera el límit de {config.settings.upload_max_mb:g} MB.", 413)
            out.write(chunk)
    if size == 0:
        raise StudioError("El fitxer és buit.", 422)
    return size


@router.post("/upload", response_model=Project)
async def upload(file: UploadFile = File(...), context: str = Form(""),
                 profile: str = Form("extended")) -> Project:
    """Sube un vídeo con su contexto (texto libre) y el perfil Breu/Extensa; crea el proyecto."""
    try:
        if profile not in studio.PROFILE_IDS:
            raise StudioError("El perfil ha de ser «breu» o «extensa».")
        ext = studio.check_extension(file.filename or "", file.content_type)
        context = studio.clean_context(context)
        video_id = studio.new_video_id(file.filename or "video")
        folder = paths.uploads_dir()
        folder.mkdir(parents=True, exist_ok=True)
        raw = folder / f".{video_id}.upload{ext}"
        dest = folder / f"{video_id}.mp4"
        try:
            size = await _receive(file, ext, raw)
            duration = await asyncio.to_thread(probe, raw)
            if duration > config.settings.upload_max_seconds:
                raise StudioError(f"El vídeo dura {duration / 60:.1f} min i el límit és de "
                                  f"{config.settings.upload_max_seconds / 60:g} min.", 413)
            if ext == ".mp4":
                raw.replace(dest)
            else:
                await asyncio.to_thread(to_mp4, raw, dest)
        finally:
            raw.unlink(missing_ok=True)
        proj = Project(video_id=video_id, filename=studio.sanitize_stem(file.filename or "video") + ".mp4",
                       profile=profile, context=context, duration=round(duration, 3),
                       size=dest.stat().st_size if dest.is_file() else size, created=studio._now())
        studio.save_project(proj)
        return proj
    except StudioError as exc:
        raise _fail(exc) from exc


# --- proyectos -----------------------------------------------------------------------------------------------

@router.get("/projects", response_model=list[Project])
def projects() -> list[Project]:
    return studio.list_projects()


class ProjectState(BaseModel):
    project: Project
    speech: list[tuple[float, float]]
    has_manifest: bool
    can_restore: bool


@router.get("/{video_id}", response_model=ProjectState)
def project_state(video_id: str) -> ProjectState:
    project = _project(video_id)
    folder = paths.studio_dir(video_id)
    return ProjectState(project=project, speech=studio.speech_regions(video_id),
                        has_manifest=(folder / "edited.json").is_file(),
                        can_restore=(folder / "original.json").is_file())


@router.get("/{video_id}/manifest", response_model=EditedManifest)
def get_manifest(video_id: str) -> EditedManifest:
    _project(video_id)
    manifest = studio.load_manifest(video_id)
    if manifest is None:
        raise HTTPException(404, "Encara no hi ha cap manifest per a aquest vídeo.")
    return manifest


@router.put("/{video_id}/manifest", response_model=EditedManifest)
def put_manifest(video_id: str, body: ManifestIn) -> EditedManifest:
    _project(video_id)
    try:
        return studio.save_manifest(video_id, body)
    except StudioError as exc:
        raise _fail(exc) from exc


@router.post("/{video_id}/manifest/restore", response_model=EditedManifest)
def restore_manifest(video_id: str) -> EditedManifest:
    """Descarta las ediciones y vuelve a la versión del motor (solo si el creador lo pide)."""
    try:
        return studio.restore_original(video_id)
    except StudioError as exc:
        raise _fail(exc) from exc


# --- voz ------------------------------------------------------------------------------------------------------

class SynthRequest(BaseModel):
    text: str = Field(min_length=1, max_length=studio.TEXT_MAX_CHARS * 2)
    start: float = Field(default=0.0, ge=0)
    mode: Literal["duck", "pause"] = "duck"


class SynthResponse(BaseModel):
    audio_url: str
    duration: float
    text: str
    fits: bool
    overlap_seconds: float
    free_seconds: float
    suggest_pause: bool


def get_speaker() -> Callable[[str], bytes]:
    """Función texto -> WAV: Matxa, o silencio si el servidor corre sin red (STREAM_OFFLINE)."""
    if config.settings.stream_offline:
        from .pipeline import stubs

        return lambda text: stubs.speak(text, None, network=False).audio
    from .pipeline import tts

    return lambda text: tts.speak(text, None).audio


@router.post("/{video_id}/synthesize", response_model=SynthResponse)
async def synthesize(video_id: str, req: SynthRequest) -> SynthResponse:
    """Sintetiza con Matxa el texto editado y comprueba si cabe (atenuado) sin pisar el diálogo."""
    project = _project(video_id)
    text = " ".join(req.text.split())
    if not text:
        raise HTTPException(422, "Escriu el text de la descripció.")
    if len(text) > studio.TEXT_MAX_CHARS:
        raise HTTPException(422, f"La descripció no pot passar de {studio.TEXT_MAX_CHARS} caràcters.")
    if req.start >= project.duration:
        raise HTTPException(422, "L'inici és després del final del vídeo.")
    try:
        wav = await asyncio.to_thread(get_speaker(), text)
    except MissingAinaKeyError as exc:
        raise HTTPException(503, "La veu (Matxa) no està disponible: falta la clau d'AINA al servidor.") from exc
    except Exception as exc:  # noqa: BLE001
        log.error("síntesis falló: %s", exc)
        raise HTTPException(502, "Matxa no ha respost. Torna-ho a provar d'aquí un moment.") from exc
    url, seconds = studio.store_synthesis(video_id, text, wav)
    speech = await asyncio.to_thread(studio.speech_regions, video_id)
    return SynthResponse(audio_url=url, duration=round(seconds, 3), text=text,
                         **studio.fit_report(req.start, seconds, req.mode, speech))


# --- exportaciones ----------------------------------------------------------------------------------------------

class ExportRequest(BaseModel):
    kind: Literal["mp4", "vtt", "audio", "json"]
    audio_format: Literal["wav", "mp3"] = "wav"


class ExportResponse(BaseModel):
    kind: str
    filename: str
    url: str
    size: int
    cached: bool


@router.post("/{video_id}/exports", response_model=ExportResponse)
async def create_export(video_id: str, req: ExportRequest) -> ExportResponse:
    _project(video_id)
    try:
        info = await asyncio.to_thread(export.run_export, video_id, req.kind, req.audio_format)
    except export.ExportError as exc:
        raise _fail(exc) from exc
    return ExportResponse(kind=req.kind, filename=info.filename, size=info.size, cached=info.cached,
                          url=f"/studio/{video_id}/exports/{info.name}")


_MEDIA_TYPES = {"mp4": "video/mp4", "vtt": "text/vtt", "wav": "audio/wav", "mp3": "audio/mpeg",
                "json": "application/json"}


@router.get("/{video_id}/exports/{name}")
def download_export(video_id: str, name: str, filename: str | None = None) -> FileResponse:
    """Descarga una exportación ya generada (el nombre es el hash devuelto por POST)."""
    project = _project(video_id)
    if not re.match(export.EXPORT_NAME_RE, name):
        raise HTTPException(404, "No s'ha trobat l'exportació.")
    path = export.exports_dir(video_id) / name
    if not path.is_file():
        raise HTTPException(404, "No s'ha trobat l'exportació.")
    ext = name.rsplit(".", 1)[1]
    kind = {"mp4": "mp4", "vtt": "vtt", "json": "json"}.get(ext, "audio")
    return FileResponse(path, media_type=_MEDIA_TYPES[ext], filename=export.download_name(project, kind, ext))
