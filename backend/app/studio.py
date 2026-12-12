"""Estudio de creadores: proyectos subidos, manifiesto editado y comprobación de encaje.

Un proyecto es un vídeo subido por el creador con su contexto en texto libre y su perfil (Breu/Extensa).
El manifiesto editado vive en `<cache>/studio/<id>/edited.json`, separado de la caché del motor: volver a
procesar el vídeo nunca lo toca; solo se sobrescribe si el creador lo pide (`restore_original`).
Las rutas del disco no salen nunca de aquí: el cliente solo ve ids y URLs `/media/...`.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import unicodedata
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import config, paths
from .pipeline import context as ctx
from .schemas import Segment

EXTENSIONS = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
CONTENT_TYPES = frozenset(EXTENSIONS.values())
CONTEXT_MAX_CHARS = ctx.SHEET_TEXT_MAX_CHARS
TEXT_MAX_CHARS = 400  # una descripción más larga que esto no es una descripción
MAX_SEGMENTS = 400
DUCK_OVERLAP_TOLERANCE = 0.2  # s de diálogo que se tolera bajo una descripción atenuada
PAUSE_MAX_SECONDS = 60.0
PROFILE_IDS = ("brief", "extended")
Profile = Literal["brief", "extended"]


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_id: str
    filename: str  # nombre visible, ya saneado
    profile: Profile
    context: str = ""
    duration: float
    size: int
    created: str


class EditSegment(Segment):
    """Segmento del editor: como `Segment`, con id estable y origen (motor o creador)."""

    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,48}$")
    origin: Literal["engine", "user"] = "engine"
    edited: bool = False

    @field_validator("text")
    @classmethod
    def _text_limits(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value.get("ca", "")) > TEXT_MAX_CHARS:
            raise ValueError(f"la descripció no pot passar de {TEXT_MAX_CHARS} caràcters")
        return {k: " ".join(v.split()) for k, v in value.items()}

    @model_validator(mode="after")
    def _bounded(self) -> "EditSegment":
        if self.end - self.start > PAUSE_MAX_SECONDS:
            raise ValueError("un segment no pot durar més d'un minut")
        return self


class ManifestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segments: list[EditSegment] = Field(max_length=MAX_SEGMENTS)
    initial: bool = False  # primera versió que arriba del motor: es guarda també com a original


class Warning_(BaseModel):
    id: str
    code: Literal["overlaps_dialogue", "overlaps_ad"]
    message: str


class EditedManifest(BaseModel):
    video_id: str
    duration: float
    updated: str
    segments: list[EditSegment]
    warnings: list[Warning_] = Field(default_factory=list)


class StudioError(Exception):
    """Error de validación apto para el usuario (`message` en catalán)."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message, self.status = message, status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# --- subida: nombres, tipo y contexto -----------------------------------------------------------------

def sanitize_stem(filename: str) -> str:
    """Nombre de fichero seguro y legible: sin directorios, sin acentos, solo [A-Za-z0-9_-], máx. 40."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = Path(name).stem
    ascii_ = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_).strip("-_")[:40] or "video"


def check_extension(filename: str, content_type: str | None) -> str:
    """Extensión permitida (.mp4/.mov/.webm) y tipo MIME de vídeo coherente; si no, StudioError 415."""
    ext = Path((filename or "").replace("\\", "/").rsplit("/", 1)[-1]).suffix.lower()
    if ext not in EXTENSIONS:
        raise StudioError("Format no admès: puja un vídeo MP4, MOV o WebM.", 415)
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype not in CONTENT_TYPES:
        raise StudioError("El fitxer no sembla un vídeo MP4, MOV o WebM.", 415)
    return ext


def sniff_container(head: bytes) -> str | None:
    """Contenedor por los primeros bytes: «mp4» (ISO/QuickTime: `ftyp`) o «webm» (EBML); None si no."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    return None


def clean_context(text: str | None) -> str:
    text = (text or "").replace("\r", "").replace("\x00", "").strip()
    if len(text) > CONTEXT_MAX_CHARS:
        raise StudioError(f"El context no pot passar de {CONTEXT_MAX_CHARS} caràcters.")
    return text


def new_video_id(filename: str) -> str:
    return f"{sanitize_stem(filename)}-{secrets.token_hex(4)}"


# --- proyectos -----------------------------------------------------------------------------------------

def save_project(project: Project) -> None:
    folder = paths.studio_dir(project.video_id)
    _write_atomic(folder / "project.json", project.model_dump_json(indent=2))
    sheet = ctx.sheet_from_text(project.context)
    if sheet is not None:
        _write_atomic(folder / "sheet.json", sheet.model_dump_json(indent=2))
    else:
        (folder / "sheet.json").unlink(missing_ok=True)


def load_project(video_id: str) -> Project | None:
    if not paths.valid_id(video_id):
        return None
    try:
        return Project.model_validate_json((paths.studio_dir(video_id) / "project.json").read_text())
    except (OSError, ValueError):
        return None


def list_projects(limit: int = 50) -> list[Project]:
    root = config.settings.cache_dir / "studio"
    found = [p for d in root.iterdir() if d.is_dir() and (p := load_project(d.name))] if root.is_dir() else []
    return sorted(found, key=lambda p: p.created, reverse=True)[:limit]


def project_profile(video_id: str) -> str | None:
    """Perfil del proyecto del vídeo (None si no es un proyecto del estudio: vídeos de demo)."""
    project = load_project(video_id)
    return project.profile if project else None


def video_path(video_id: str) -> Path:
    path = paths.uploads_dir() / f"{video_id}.mp4"
    if not paths.valid_id(video_id) or not path.is_file():
        raise StudioError("No s'ha trobat el vídeo.", 404)
    return path


# --- audio ------------------------------------------------------------------------------------------------

def audio_file(video_id: str, audio_url: str) -> Path:
    """Fichero WAV de una URL `/media/...` del propio proyecto. StudioError si sale de él o no existe."""
    bad = StudioError("L'àudio d'una descripció no és vàlid.")
    if not audio_url.startswith("/media/") or "\\" in audio_url or "\x00" in audio_url:
        raise bad
    parts = audio_url[len("/media/"):].split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts) or not parts[-1].endswith(".wav"):
        raise bad
    if parts[:1] != [video_id] and parts[:2] != ["studio", video_id]:
        raise bad
    root = config.settings.cache_dir.resolve()
    path = (root / Path(*parts)).resolve()
    if root not in path.parents or not path.is_file():
        raise bad
    return path


def wav_duration(path_or_bytes: Path | bytes) -> float:
    import io

    src = io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, bytes) else str(path_or_bytes)
    with wave.open(src, "rb") as wav:
        frames, rate = wav.getnframes(), wav.getframerate()
    if not frames or not rate:
        raise ValueError("L'àudio està buit")
    return frames / rate


def store_synthesis(video_id: str, text: str, wav: bytes) -> tuple[str, float]:
    """Guarda el WAV de un texto editado y devuelve (audio_url, duración); mismo texto, mismo fichero."""
    key = hashlib.sha256(f"{text}|{config.settings.aina_tts_voice}|{config.TTS_TARGET_LUFS}".encode()).hexdigest()[:12]
    name = f"ed-{key}.wav"
    folder = paths.studio_dir(video_id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (name + ".tmp")
    tmp.write_bytes(wav)
    tmp.replace(folder / name)
    return f"/media/studio/{video_id}/{name}", wav_duration(wav)


# --- diálogo y encaje -------------------------------------------------------------------------------------

def speech_regions(video_id: str) -> list[tuple[float, float]]:
    """Tramos con voz del vídeo: de la preparación del motor, de la caché propia o calculados (silero)."""
    folder = paths.studio_dir(video_id)
    cached = folder / "speech.json"
    try:
        return [(float(a), float(b)) for a, b in json.loads(cached.read_text())]
    except (OSError, ValueError, TypeError):
        pass
    regions: list[tuple[float, float]] | None = None
    try:
        raw = json.loads((config.settings.cache_dir / video_id / "prepared.json").read_text()).get("speech")
        regions = None if raw is None else [(float(a), float(b)) for a, b in raw]
    except (OSError, ValueError, TypeError):
        pass
    if regions is None:
        audio = config.settings.cache_dir / video_id / "audio_16k.wav"
        try:
            from .pipeline.gaps import detect_speech

            regions = detect_speech(audio) if audio.is_file() else []
        except Exception:  # noqa: BLE001  (sin silero o audio dañado: sin diálogo conocido)
            regions = []
    _write_atomic(cached, json.dumps(regions))
    return regions


def overlap_seconds(start: float, end: float, speech: list[tuple[float, float]]) -> float:
    return sum(max(0.0, min(end, b) - max(start, a)) for a, b in speech)


def free_seconds(start: float, speech: list[tuple[float, float]], limit: float) -> float:
    """Segundos libres de diálogo desde `start` (0 si ya habla alguien), con tope `limit`."""
    nxt = min((a for a, b in speech if b > start), default=None)
    if nxt is None:
        return limit
    return max(0.0, min(limit, nxt - start))


def fit_report(start: float, audio_seconds: float, mode: str, speech: list[tuple[float, float]]) -> dict:
    """Encaje de una descripción: una atenuada no debe pisar diálogo; una con pausa siempre cabe."""
    overlap = overlap_seconds(start, start + audio_seconds, speech) if mode == "duck" else 0.0
    fits = overlap <= DUCK_OVERLAP_TOLERANCE
    return {"fits": fits, "overlap_seconds": round(overlap, 2),
            "free_seconds": round(free_seconds(start, speech, 3600.0), 2),
            "suggest_pause": mode == "duck" and not fits}


# --- manifiesto editado -----------------------------------------------------------------------------------

def _validate_segments(project: Project, segments: list[EditSegment]) -> list[EditSegment]:
    ids = [s.id for s in segments]
    if len(set(ids)) != len(ids):
        raise StudioError("Hi ha descripcions amb el mateix identificador.")
    ordered = sorted(segments, key=lambda s: s.start)
    for s in ordered:
        if s.start >= project.duration:
            raise StudioError("Una descripció comença després del final del vídeo.")
        if s.mode == "duck" and s.end > project.duration + 0.05:
            raise StudioError("Una descripció atenuada acaba després del final del vídeo.")
        audio_file(project.video_id, s.audio_url)  # el audio existe y es del proyecto
    return ordered


def compute_warnings(segments: list[EditSegment], speech: list[tuple[float, float]]) -> list[Warning_]:
    out: list[Warning_] = []
    ordered = sorted(segments, key=lambda s: s.start)
    for i, s in enumerate(ordered):
        if s.mode == "duck" and (o := overlap_seconds(s.start, s.end, speech)) > DUCK_OVERLAP_TOLERANCE:
            out.append(Warning_(id=s.id, code="overlaps_dialogue",
                                message=f"Trepitja {o:.1f} s de diàleg: prova el mode pausa."))
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        if nxt is not None and s.end > nxt.start + 0.05:
            out.append(Warning_(id=s.id, code="overlaps_ad", message="Se superposa amb la descripció següent."))
    return out


def _manifest_path(video_id: str, name: str) -> Path:
    return paths.studio_dir(video_id) / name


def load_manifest(video_id: str, name: str = "edited.json") -> EditedManifest | None:
    project = load_project(video_id)
    if project is None:
        return None
    try:
        data = json.loads(_manifest_path(video_id, name).read_text())
        segs = [EditSegment.model_validate(s) for s in data["segments"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return EditedManifest(video_id=video_id, duration=project.duration, updated=data.get("updated", ""),
                          segments=segs, warnings=compute_warnings(segs, speech_regions(video_id)))


def save_manifest(video_id: str, body: ManifestIn) -> EditedManifest:
    project = load_project(video_id)
    if project is None:
        raise StudioError("No s'ha trobat el projecte.", 404)
    segments = _validate_segments(project, body.segments)
    payload = json.dumps({"version": 1, "updated": _now(),
                          "segments": [s.model_dump() for s in segments]}, ensure_ascii=False, indent=2)
    if body.initial and not _manifest_path(video_id, "original.json").is_file():
        _write_atomic(_manifest_path(video_id, "original.json"), payload)
    _write_atomic(_manifest_path(video_id, "edited.json"), payload)
    return load_manifest(video_id)  # type: ignore[return-value]


def restore_original(video_id: str) -> EditedManifest:
    """Descarta las ediciones: vuelve a lo que generó el motor (petición explícita del creador)."""
    original = _manifest_path(video_id, "original.json")
    if load_project(video_id) is None or not original.is_file():
        raise StudioError("No hi ha cap versió original per restaurar.", 404)
    _write_atomic(_manifest_path(video_id, "edited.json"), original.read_text())
    return load_manifest(video_id)  # type: ignore[return-value]
