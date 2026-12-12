"""Exportaciones del estudio (ffmpeg): MP4 con la AD mezclada, WebVTT, pista de audio y manifiesto JSON.

Todo sale del manifiesto editado y se guarda en `<cache>/studio/<id>/exports/<hash>.<ext>`: el hash cubre
el vídeo, el formato y cada segmento (tiempos, modo, texto y audio), así que repetir una exportación sin
cambios es instantáneo y cualquier edición produce un fichero nuevo.

MP4: el audio del vídeo baja al DUCK_VOLUME (con rampa de 0,2 s) bajo cada AD «duck»; en cada AD «pause» el
fotograma se congela mientras suena la voz (el audio original se rellena con silencio). Salen dos pistas de
audio: la mezcla con audiodescripción (por defecto) y el original, en sincronía con el vídeo alargado.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from . import config, paths, studio
from .studio import EditSegment, Project

log = logging.getLogger("descriu.export")

KINDS = ("mp4", "vtt", "audio", "json")
AUDIO_FORMATS = ("wav", "mp3")
EXPORT_VERSION = 1
EXPORT_TEXT_VERSION = 2  # Los ficheros de texto se escriben siempre en UTF-8 y con saltos LF.
FFMPEG_TIMEOUT = 1800  # s
RAMP = 0.2  # s de rampa del volumen al entrar y salir de una AD atenuada
FREEZE_MIN = 0.05  # s: una pausa nunca congela menos que esto
EXPORT_NAME_RE = r"^[a-f0-9]{16}\.(mp4|vtt|wav|mp3|json)$"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ExportError(Exception):
    """Fallo de la exportación; `message` es apto para el usuario (catalán)."""

    def __init__(self, message: str, status: int = 500):
        super().__init__(message)
        self.message, self.status = message, status


@dataclass(frozen=True)
class Item:
    """Una AD lista para mezclar: dónde empieza en el vídeo original, su modo y su audio."""

    start: float
    mode: str
    wav: Path
    seconds: float


@dataclass(frozen=True)
class ExportInfo:
    name: str
    filename: str
    size: int
    cached: bool


# --- texto: WebVTT y JSON ---------------------------------------------------------------------------------

def _ts(s: float) -> str:
    h, rest = divmod(max(0.0, s), 3600)
    m, sec = divmod(rest, 60)
    return f"{int(h):02d}:{int(m):02d}:{sec:06.3f}"


def vtt_text(segments: list[EditSegment]) -> str:
    cues = []
    for i, s in enumerate(sorted(segments, key=lambda x: x.start), 1):
        text = s.text["ca"].replace("&", "&amp;").replace("<", "&lt;").replace("-->", "→")
        cues.append(f"{i}\n{_ts(s.start)} --> {_ts(s.end)}\n{text}")
    return "WEBVTT\n\n" + "\n\n".join(cues) + ("\n" if cues else "")


def json_text(project: Project, segments: list[EditSegment]) -> str:
    data = {"video_id": project.video_id, "duration": project.duration, "profile": project.profile,
            "segments": [s.model_dump() for s in sorted(segments, key=lambda x: x.start)]}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


# --- ffmpeg ---------------------------------------------------------------------------------------------------

def _run(cmd: list[str]) -> None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise ExportError("L'exportació ha trigat massa i s'ha cancel·lat.") from exc
    except OSError as exc:
        raise ExportError("No s'ha trobat ffmpeg al servidor.") from exc
    if proc.returncode != 0:
        log.error("ffmpeg ha fallat (%d): %s", proc.returncode, proc.stderr.strip()[-800:])
        raise ExportError("No s'ha pogut generar l'exportació.")


def _has_audio(video: Path) -> bool:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True, timeout=60)
    return bool(out.stdout.strip())


def _fps(video: Path) -> str:
    """Fotogramas por segundo del vídeo como fracción de ffprobe («30000/1001»); 25 si no se sabe."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True, timeout=60)
    value = out.stdout.strip()
    return value if re.fullmatch(r"\d+/\d+", value) and not value.startswith("0/") else "25"


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def audio_track_cmd(items: list[Item], duration: float, fmt: str, out: Path) -> list[str]:
    """Pista de solo AD sobre la línea de tiempo original (las pausas se colocan en su inicio)."""
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-t", f"{duration:.3f}",
           "-i", "anullsrc=r=44100:cl=mono"]
    for it in items:
        cmd += ["-i", str(it.wav)]
    codec = ["-c:a", "pcm_s16le"] if fmt == "wav" else ["-c:a", "libmp3lame", "-q:a", "2"]
    if not items:
        return [*cmd, "-map", "0:a", *codec, "-f", "wav" if fmt == "wav" else "mp3", str(out)]
    parts = [f"[{k}:a]aresample=44100,aformat=channel_layouts=mono,adelay={_ms(it.start)}:all=1[a{k}]"
             for k, it in enumerate(items, 1)]
    labels = "".join(f"[a{k}]" for k in range(len(items) + 1)).replace("[a0]", "[0:a]")
    graph = ";".join([*parts, f"{labels}amix=inputs={len(items) + 1}:normalize=0:duration=first,alimiter=limit=0.95[out]"])
    return [*cmd, "-filter_complex", graph, "-map", "[out]", "-t", f"{duration:.3f}", *codec,
            "-f", "wav" if fmt == "wav" else "mp3", str(out)]


def _ramp_gain(items: list[Item], offsets: dict[int, float]) -> str:
    """Expresión de ganancia del audio original: baja al DUCK_VOLUME bajo cada AD atenuada."""
    terms = []
    for k, it in enumerate(items):
        if it.mode != "duck":
            continue
        a = it.start + offsets[k]
        b = a + it.seconds
        terms.append(f"max(0,min(1,min((t-{a:.3f})/{RAMP},({b:.3f}-t)/{RAMP})))")
    if not terms:
        return "1"
    drop = 1 - config.DUCK_VOLUME
    return f"1-{drop}*min(1,{'+'.join(terms)})"


def mp4_cmd(video: Path, duration: float, items: list[Item], has_audio: bool, out: Path,
            fps: str = "25") -> list[str]:
    """MP4 con la AD mezclada (ver cabecera del módulo). Sin pausas, el vídeo se copia sin recodificar."""
    pauses = sorted((k for k, it in enumerate(items) if it.mode == "pause"), key=lambda k: items[k].start)
    # Desfase de cada AD en el vídeo de salida: suma de lo que han alargado las pausas anteriores.
    offsets: dict[int, float] = {}
    shift = 0.0
    for k in sorted(range(len(items)), key=lambda k: (items[k].start, items[k].mode != "pause")):
        offsets[k] = shift
        if items[k].mode == "pause":
            shift += max(items[k].seconds, FREEZE_MIN)

    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(video)]
    for it in items:
        cmd += ["-i", str(it.wav)]
    graph: list[str] = []
    pieces: list[tuple[str, float]] = []  # (clave, duración) de cada trozo en orden de salida
    t = 0.0
    cut = min(duration, max(0.0, duration))
    points = [(min(items[k].start, cut - 0.05), max(items[k].seconds, FREEZE_MIN)) for k in pauses]
    n_v = 0
    vlabels: list[str] = []
    alabels: list[str] = []

    def src_audio(a: float, b: float, label: str) -> str:
        if has_audio:
            return (f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
                    f"aformat=channel_layouts=stereo[{label}]")
        return f"anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.3f},asetpts=PTS-STARTPTS[{label}]"

    for p, d in [*points, (cut, 0.0)]:
        if p - t > 0.001:
            if points:  # sin pausas el vídeo no se toca (se copia)
                graph.append(f"[0:v]trim=start={t:.3f}:end={p:.3f},setpts=PTS-STARTPTS[v{n_v}]")
            graph.append(src_audio(t, p, f"s{n_v}"))
            vlabels.append(f"[v{n_v}]")
            alabels.append(f"[s{n_v}]")
            n_v += 1
        if d > 0:
            graph.append(f"[0:v]trim=start={p:.3f}:end={min(cut, p + 0.5):.3f},setpts=PTS-STARTPTS,"
                         f"select=eq(n\\,0),tpad=stop_mode=clone:stop_duration={d:.3f},trim=duration={d:.3f},"
                         f"setpts=PTS-STARTPTS[v{n_v}]")
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f},asetpts=PTS-STARTPTS[s{n_v}]")
            vlabels.append(f"[v{n_v}]")
            alabels.append(f"[s{n_v}]")
            n_v += 1
        t = p
    graph.append(f"{''.join(alabels)}concat=n={len(alabels)}:v=0:a=1[orig]")
    graph.append("[orig]asplit=2[orig1][orig2]")
    graph.append(f"[orig1]volume='{_ramp_gain(items, offsets)}':eval=frame[duck]")
    ad_labels = []
    for k, it in enumerate(items, 1):
        graph.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,"
                     f"adelay={_ms(it.start + offsets[k - 1])}:all=1[ad{k}]")
        ad_labels.append(f"[ad{k}]")
    graph.append(f"[duck]{''.join(ad_labels)}amix=inputs={len(items) + 1}:normalize=0:duration=first,"
                 f"alimiter=limit=0.95[mix]")
    if points:
        graph.append(f"{''.join(vlabels)}concat=n={len(vlabels)}:v=1:a=0,"
                     f"fps={fps},scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]")
        vcodec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
        vmap = "[vout]"
    else:
        vcodec = ["-c:v", "copy"]
        vmap = "0:v:0"
    return [*cmd, "-filter_complex", ";".join(graph), "-map", vmap, "-map", "[mix]", "-map", "[orig2]",
            *vcodec, "-c:a", "aac", "-b:a", "192k",
            "-metadata:s:a:0", "title=Amb audiodescripció", "-metadata:s:a:0", "language=cat",
            "-metadata:s:a:1", "title=Original", "-disposition:a:0", "default", "-disposition:a:1", "0",
            "-movflags", "+faststart", str(out)]


# --- orquestación y caché -------------------------------------------------------------------------------

def _items(project: Project, segments: list[EditSegment]) -> list[Item]:
    out = []
    for s in sorted(segments, key=lambda x: x.start):
        wav = studio.audio_file(project.video_id, s.audio_url)
        out.append(Item(s.start, s.mode, wav, studio.wav_duration(wav)))
    return out


def export_key(project: Project, segments: list[EditSegment], video: Path, kind: str, fmt: str) -> str:
    st = video.stat()
    parts = []
    for s in sorted(segments, key=lambda x: x.start):
        wav = studio.audio_file(project.video_id, s.audio_url)
        parts.append([s.start, s.end, s.mode, s.text["ca"], s.audio_url, wav.stat().st_size, wav.stat().st_mtime_ns])
    version = EXPORT_TEXT_VERSION if kind in ("vtt", "json") else EXPORT_VERSION
    blob = json.dumps([version, kind, fmt, project.duration, st.st_size, st.st_mtime_ns, parts])
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def exports_dir(video_id: str) -> Path:
    return paths.studio_dir(video_id) / "exports"


def _extension(kind: str, fmt: str) -> str:
    return {"mp4": "mp4", "vtt": "vtt", "json": "json", "audio": fmt}[kind]


def download_name(project: Project, kind: str, fmt: str) -> str:
    suffix = {"mp4": "audiodescripcio", "vtt": "audiodescripcio", "json": "audiodescripcio",
              "audio": "veu-audiodescripcio"}[kind]
    return f"{studio.sanitize_stem(project.filename)}-{suffix}.{_extension(kind, fmt)}"


def run_export(video_id: str, kind: str, fmt: str = "wav") -> ExportInfo:
    """Genera (o reutiliza) la exportación `kind` del manifiesto editado del proyecto."""
    if kind not in KINDS or fmt not in AUDIO_FORMATS:
        raise ExportError("Tipus d'exportació desconegut.", 422)
    project = studio.load_project(video_id)
    manifest = studio.load_manifest(video_id)
    if project is None:
        raise ExportError("No s'ha trobat el projecte.", 404)
    if manifest is None:
        raise ExportError("Encara no hi ha descripcions per exportar.", 409)
    try:
        video = studio.video_path(video_id)
        key = export_key(project, manifest.segments, video, kind, fmt)
    except studio.StudioError as exc:
        raise ExportError(exc.message, exc.status) from exc
    name = f"{key}.{_extension(kind, fmt)}"
    out = exports_dir(video_id) / name
    filename = download_name(project, kind, fmt)
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if out.is_file():
            return ExportInfo(name, filename, out.stat().st_size, True)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{key}.part{out.suffix}")
        tmp.unlink(missing_ok=True)
        try:
            if kind == "vtt":
                tmp.write_text(vtt_text(manifest.segments), encoding="utf-8", newline="\n")
            elif kind == "json":
                tmp.write_text(json_text(project, manifest.segments), encoding="utf-8", newline="\n")
            elif kind == "audio":
                _run(audio_track_cmd(_items(project, manifest.segments), project.duration, fmt, tmp))
            else:
                _run(mp4_cmd(video, project.duration, _items(project, manifest.segments), _has_audio(video), tmp,
                             _fps(video)))
            tmp.replace(out)
        except studio.StudioError as exc:
            raise ExportError(exc.message, exc.status) from exc
        finally:
            tmp.unlink(missing_ok=True)
    return ExportInfo(name, filename, out.stat().st_size, False)
