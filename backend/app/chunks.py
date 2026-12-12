"""B2. Procesado por trozos (chunks) de un vídeo, con caché por trozo.

El vídeo se prepara una sola vez (`prepare`: ingesta + huecos + transcripción) y
después cada trozo de `chunk_seconds` se procesa por separado (`process_chunk`)
reutilizando el pipeline de la fase 1 (`process_gaps`). Un hueco pertenece al
trozo donde EMPIEZA. La colocación de los segmentos solo depende del hueco, de
la duración del audio y del siguiente hueco del vídeo entero, así que el
resultado no depende del orden en que se procesen los trozos.

Estructura en CACHE_DIR/<video_id>/:

    prepared.json      huecos, planos y contexto (huella del vídeo + parámetros)
    chunks/<n>.json    estado ("done" | "failed"), segmentos y latencias del trozo n
    ad-<start>.wav     audio de cada segmento (/media/<video_id>/ad-<start>.wav)
"""

from __future__ import annotations

import asyncio
import bisect
import dataclasses
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import cache
from . import config, profile
from .config import PAUSE_MIN_INTERVAL_SECONDS, settings
from .pipeline import context as ctx
from .pipeline.decide import PrevDescription
from .pipeline.gaps import Gap, find_gaps
from .pipeline.ingest import IngestResult, Shot, ingest
from .pipeline.lookback import add_lookback
from .pipeline.memory import VideoMemory
from .pipeline.opening import add_opening
from .pipeline.orchestrator import Steps, pipeline_version, _call, _speech, engine_mode, process_gaps, warn_if_clipped
from .schemas import StreamSegment, stream_segment_id

log = logging.getLogger("descriu.chunks")

PREPARED_VERSION = 5  # 5: ficha de contexto; 4: tramos de voz (diálogo con tiempos)
TAIL_TOLERANCE = 0.5  # s
_STAGES = ("vision", "decide", "write", "speak")


@dataclass
class Prepared:
    """Resultado, calculado una vez por vídeo, que comparten todos los trozos."""

    video_id: str
    video_path: Path
    duration: float
    ing: IngestResult
    gaps: list[Gap]
    context: str = ""
    chunk_seconds: float = 30.0
    sheet: ctx.VideoSheet | None = None
    speech: list[tuple[float, float]] | None = None  # tramos de voz (None: sin diálogo con tiempos)
    n_chunks: int = field(init=False)

    def __post_init__(self) -> None:
        # Un resto final de menos de TAIL_TOLERANCE s se une al último trozo (p. ej. 180,001 s
        # no debe crear un trozo de 0,001 s).
        self.n_chunks = max(1, math.ceil(self.duration / self.chunk_seconds - TAIL_TOLERANCE / self.chunk_seconds))
        self._starts = [g.start for g in self.gaps]

    def chunk_range(self, n: int) -> tuple[float, float]:
        """Intervalo [start, end) del trozo n; el final se recorta a la duración."""
        end = self.duration if n == self.n_chunks - 1 else min((n + 1) * self.chunk_seconds, self.duration)
        return n * self.chunk_seconds, end

    def chunk_of(self, t: float) -> int:
        """Trozo que contiene el instante t (acotado a los trozos existentes)."""
        return min(max(int(t // self.chunk_seconds), 0), self.n_chunks - 1)

    def gaps_in(self, n: int) -> list[Gap]:
        """Huecos que EMPIEZAN dentro del trozo n."""
        return [g for g in self.gaps if self.chunk_of(g.start) == n]

    def next_gap_start(self, gap: Gap) -> float | None:
        """Inicio del siguiente hueco de TODO el vídeo (None si es el último)."""
        i = bisect.bisect_right(self._starts, gap.start)
        return self._starts[i] if i < len(self._starts) else None


@dataclass
class ChunkResult:
    n: int
    start: float
    end: float
    status: str  # "done" | "failed"
    segments: list[StreamSegment] = field(default_factory=list)
    error: str | None = None
    timings: dict[str, Any] = field(default_factory=dict)
    memory: dict[str, Any] | None = None  # VideoMemory al terminar el trozo

    def to_json(self) -> dict[str, Any]:
        return {"n": self.n, "start": self.start, "end": self.end, "status": self.status,
                "segments": [s.model_dump() for s in self.segments], "error": self.error,
                "timings": self.timings, "memory": self.memory}


# --- utilidades de caché -----------------------------------------------------

def _dir(video_id: str, cache_dir: Path | None) -> Path:
    return cache.video_dir(video_id, cache_dir)


def _write_json(path: Path, data: Any) -> None:
    """Escritura atómica: fichero temporal y reemplazo."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(path)


def _norm(data: Any) -> Any:
    """Normaliza a lo que devolvería un viaje por JSON (para comparar parámetros)."""
    return json.loads(json.dumps(data))


_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _lock(video_id: str) -> asyncio.Lock:
    # Un candado por vídeo y por bucle de eventos (los tests crean varios bucles).
    key = (id(asyncio.get_running_loop()), video_id)
    return _locks.setdefault(key, asyncio.Lock())


# --- preparación del vídeo ---------------------------------------------------

def _shot_to(s: Shot | None) -> dict | None:
    return None if s is None else {"start": s.start, "end": s.end}


def _shot_from(d: dict | None) -> Shot | None:
    return None if d is None else Shot(d["start"], d["end"])


def _gap_to(g: Gap) -> dict:
    return {"start": g.start, "end": g.end, "shot": _shot_to(g.shot), "prev_shot": _shot_to(g.prev_shot),
            "shot_index": g.shot_index, "opening": g.opening,
            "look_from": g.look_from, "look_mids": list(g.look_mids)}


def _gap_from(d: dict) -> Gap:
    return Gap(d["start"], d["end"], _shot_from(d["shot"]), _shot_from(d["prev_shot"]), d["shot_index"],
               d.get("opening", False), d.get("look_from"), tuple(d.get("look_mids", ())))


def _speech_from(raw: list | None) -> list[tuple[float, float]] | None:
    return None if raw is None else [(float(a), float(b)) for a, b in raw]


def _prepared_key(video_path: Path, min_gap: float, steps: Steps) -> dict[str, Any]:
    key = {"video": cache.fingerprint(video_path), "min_gap": min_gap,
           "transcribe": steps.transcribe is not None,
           "dialogue": steps.transcribe_region is not None,
           "sheet_gemini": "vision" not in steps.stubbed, "version": PREPARED_VERSION}
    if config.ENGINE_V4:  # los huecos llevan los márgenes de v4: no se reutilizan los de v3
        key["engine_v4"] = True
    return key


def _load_prepared(video_id: str, video_path: Path, key: dict, chunk_seconds: float,
                   cache_dir: Path | None) -> Prepared | None:
    try:
        data = json.loads((_dir(video_id, cache_dir) / "prepared.json").read_text())
        if data.get("key") != _norm(key):
            return None
        ing = IngestResult(video_id, video_path, Path(data["audio_path"]), data["duration"],
                           [Shot(s["start"], s["end"]) for s in data["shots"]])
        return Prepared(video_id, video_path, data["duration"], ing, [_gap_from(g) for g in data["gaps"]],
                        data["context"], chunk_seconds,
                        ctx.VideoSheet.model_validate(data["sheet"]) if data.get("sheet") else None,
                        _speech_from(data.get("speech")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def prepare(video_id: str, video_path: str | Path, *, min_gap: float | None = None, steps: Steps,
                  cache_dir: Path | None = None, chunk_seconds: float | None = None) -> Prepared:
    """Ingesta + huecos (+ transcripción) una sola vez por vídeo, con caché en prepared.json."""
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    chunk_seconds = chunk_seconds or settings.chunk_seconds
    min_gap = config.min_gap() if min_gap is None else min_gap
    key = _prepared_key(video_path, min_gap, steps)
    if hit := _load_prepared(video_id, video_path, key, chunk_seconds, cache_dir):
        if hit.sheet is None and "vision" not in steps.stubbed:
            # Sin ficha guardada (quizá falló Gemini): se reintenta; si sale, queda en sheet.json.
            hit.sheet = await asyncio.to_thread(ctx.load_or_build_sheet, video_id, video_path, hit.duration,
                                                use_gemini=True, cache_dir=cache_dir)
        return hit
    async with _lock(video_id):
        if hit := _load_prepared(video_id, video_path, key, chunk_seconds, cache_dir):
            return hit  # otra petición lo acaba de preparar
        totals: dict[str, float] = {}
        ing = await _call("ingest", ingest, video_path, cache_dir, timing=totals)
        ing = dataclasses.replace(ing, video_id=video_id)

        async def transcribe() -> str:
            if steps.transcribe is None:
                return ""
            try:
                return await _call("transcribe", steps.transcribe, ing.audio_path, timing=totals)
            except Exception as exc:  # noqa: BLE001
                log.warning("transcribe falló, se sigue sin contexto: %s", exc)
                return ""

        async def sheet_task() -> ctx.VideoSheet | None:
            # load_or_build_sheet nunca lanza: sin ficha, el pipeline sigue igual.
            return await asyncio.to_thread(ctx.load_or_build_sheet, video_id, video_path, ing.duration,
                                           use_gemini="vision" not in steps.stubbed, cache_dir=cache_dir)

        (gaps, context), sheet = await asyncio.gather(asyncio.gather(
            _call("gaps", find_gaps, ing.audio_path, ing.shots, min_gap, ing.duration, timing=totals),
            transcribe(),
        ), sheet_task())
        gaps = add_lookback(add_opening(list(gaps), ing), ing.shots)
        speech = await _speech(ing, steps, totals)
        log.info("%s: preparado, %d huecos (min_gap=%.1f s)", video_id, len(gaps), min_gap)
        _write_json(_dir(video_id, cache_dir) / "prepared.json", {
            "key": key, "duration": ing.duration, "audio_path": str(ing.audio_path),
            "shots": [_shot_to(s) for s in ing.shots], "gaps": [_gap_to(g) for g in gaps],
            "context": context, "speech": speech, "sheet": sheet.model_dump() if sheet else None,
            "timings": totals})
        return Prepared(video_id, video_path, ing.duration, ing, gaps, context, chunk_seconds, sheet, speech)


def params(prep: Prepared, steps: Steps, min_gap: float, profile_name: str | None = None) -> dict[str, Any]:
    """Parámetros que invalidan la caché de los trozos (`profile_name`: perfil Breu/Extensa, ver profile.py)."""
    return _norm({"video": cache.fingerprint(prep.video_path), "min_gap": min_gap, "stubbed": steps.stubbed,
                  "pipeline_version": pipeline_version(), "engine": engine_mode(steps), "chunk_seconds": prep.chunk_seconds,
                  "context": bool(prep.context), "dialogue": prep.speech is not None,
                  "sheet": ctx.sheet_digest(prep.sheet), "tts_lufs": config.TTS_TARGET_LUFS, "tts_speed": config.TTS_BASE_SPEED, **({"engine_v4": True} if config.ENGINE_V4 else {}),
                  **({"decide_mode": config.DECIDE_MODE, "cat_min": config.CAT_MIN_CONFIDENCE}
                     if config.DECIDE_MODE != "both" else {}),
                  **({"profile": profile_name} if profile_name else {})})


# --- trozos --------------------------------------------------------------------

def _chunk_path(prep: Prepared, n: int, cache_dir: Path | None) -> Path:
    return _dir(prep.video_id, cache_dir) / "chunks" / f"{n}.json"


def load_chunk(prep: Prepared, n: int, params: dict[str, Any], cache_dir: Path | None = None) -> ChunkResult | None:
    """Resultado en caché del trozo n (también si falló); None si no hay o no es válido."""
    try:
        data = json.loads(_chunk_path(prep, n, cache_dir).read_text())
        if data.get("params") != _norm(params):
            return None
        res = ChunkResult(data["n"], data["start"], data["end"], data["status"],
                          [StreamSegment.model_validate(s) for s in data["segments"]],
                          data.get("error"), data.get("timings", {}), data.get("memory"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    out = _dir(prep.video_id, cache_dir)
    if res.status == "done" and not all((out / Path(s.audio_url).name).is_file() for s in res.segments):
        return None  # falta algún audio: se vuelve a procesar
    return res


def _short_error(exc: BaseException) -> str:
    """Clase y mensaje de la excepción, sin rutas absolutas y acotado."""
    msg = str(exc)
    # Las rutas pueden contener espacios, unidades de Windows o rutas UNC. Si aparece
    # una ruta absoluta, ocultamos el mensaje completo para no filtrar fragmentos.
    if re.search(r"(?:[A-Za-z]:[\\/]|\\\\|/)", msg):
        msg = "Error durant el processament"
    return f"{type(exc).__name__}: {msg}"[:300]


PAST_TOLERANCE_SECONDS = 0.5  # (v4) segmentos que empiezan antes del trozo más que esto se descartan


def _place(prep: Prepared, results: list, cache_dir: Path | None) -> list[StreamSegment]:
    """Coloca los audios de forma determinista y los escribe como ad-<start>.wav."""
    out = _dir(prep.video_id, cache_dir)
    out.mkdir(parents=True, exist_ok=True)
    segments: list[StreamSegment] = []
    for gap, text, audio, dec in sorted(results, key=lambda r: r[0].start):
        start = round(gap.start, 3)
        end = min(start + float(audio.duration), prep.duration)
        if (nxt := prep.next_gap_start(gap)) is not None:
            end = min(end, nxt)
        if dec.mode == "duck":
            warn_if_clipped(gap, audio, dec)
            end = min(end, gap.end)
        end = round(end, 3)
        if end <= start:
            continue
        sid = stream_segment_id(start)
        if any(s.id == sid for s in segments):
            continue  # dos resultados en el mismo instante: se queda el primero (mismo id y mismo wav)
        wav = out / f"{sid}.wav"
        tmp = wav.with_name(wav.name + ".tmp")
        tmp.write_bytes(audio.audio)
        tmp.replace(wav)
        segments.append(StreamSegment(
            id=sid, start=start, end=end, text={"ca": text.strip()}, audio_url=f"/media/{prep.video_id}/{sid}.wav",
            confidence=min(1.0, max(0.0, float(dec.confidence))), review=dec.review, mode=dec.mode))
    return segments


def _last_pause_end(prep: Prepared, n: int, params: dict[str, Any], cache_dir: Path | None) -> float | None:
    """Final de la última pausa de los trozos anteriores ya procesados (None si no hay).

    Limitación: con trozos en paralelo, uno anterior aún sin terminar no cuenta, así que
    dos pausas a menos de PAUSE_MIN_INTERVAL_SECONDS a través de un límite de trozo son posibles.
    """
    ends = []
    for k in range(n - 1, -1, -1):
        if prep.chunk_range(k)[1] < prep.chunk_range(n)[0] - PAUSE_MIN_INTERVAL_SECONDS:
            break
        res = load_chunk(prep, k, params, cache_dir)
        if res is not None and res.status == "done":
            ends += [s.end for s in res.segments if s.mode == "pause"]
    return max(ends, default=None)


def _said_before(prep: Prepared, n: int, params: dict[str, Any],
                 cache_dir: Path | None) -> tuple[tuple[float, ...], float | None]:
    """(v4) Inicios de las AD de los trozos anteriores terminados de los últimos 60 s (densidad) y fin de la
    última AD (cobertura mínima). Se para en el primer trozo anterior no terminado: lo que no se sabe no
    cuenta (fin None: el motor toma el inicio del trozo, sin forzar cobertura)."""
    from .pipeline.scheduler_ad import DENSITY_WINDOW_SECONDS

    start = prep.chunk_range(n)[0]
    starts: list[float] = []
    last: float | None = 0.0 if n == 0 else None
    for k in range(n - 1, -1, -1):
        res = load_chunk(prep, k, params, cache_dir)
        if res is None or res.status != "done":
            break
        starts += [s.start for s in res.segments if s.start >= start - DENSITY_WINDOW_SECONDS]
        if last is None and res.segments:
            last = max(s.end for s in res.segments)
        if last is not None and prep.chunk_range(k)[0] < start - DENSITY_WINDOW_SECONDS:
            break
    else:
        if last is None:
            last = 0.0  # todos los trozos anteriores terminados y sin AD: nada desde el inicio del vídeo
    return tuple(sorted(starts)), last


def _memory_before(prep: Prepared, n: int, params: dict[str, Any], cache_dir: Path | None) -> VideoMemory:
    """Memoria del último trozo anterior terminado (o vacía).

    Limitación: tras un seek o con trozos en paralelo, el trozo n-1 puede no estar listo;
    se usa el más reciente anterior que lo esté, o memoria vacía, así que el lugar y el
    reparto pueden quedar desfasados (más etiquetas repetidas o una escena de más).
    """
    for k in range(n - 1, -1, -1):
        res = load_chunk(prep, k, params, cache_dir)
        if res is not None and res.status == "done" and res.memory is not None:
            return VideoMemory.from_json(res.memory)
    return VideoMemory()


def _introduced(prep: Prepared, n: int, params: dict[str, Any], cache_dir: Path | None) -> list[str]:
    """Personajes de la ficha ya nombrados en los trozos anteriores terminados en caché."""
    if not ctx.reliable(prep.sheet):
        return []
    texts: list[str] = []
    for k in range(n):
        res = load_chunk(prep, k, params, cache_dir)
        if res is not None and res.status == "done":
            texts += [s.text.get("ca", "") for s in res.segments]
    return ctx.introduced_names(prep.sheet, texts)


async def process_chunk(prep: Prepared, n: int, *, steps: Steps, params: dict[str, Any],
                        cache_dir: Path | None = None, sem: asyncio.Semaphore | None = None,
                        retry_failed: bool = True) -> ChunkResult:
    """Procesa el trozo n (o lo devuelve de la caché). Nunca lanza: un fallo se guarda como "failed"."""
    cached = load_chunk(prep, n, params, cache_dir)
    if cached is not None and (cached.status == "done" or not retry_failed):
        return cached
    start, end = prep.chunk_range(n)
    t0 = time.perf_counter()
    try:
        prev = None
        before = load_chunk(prep, n - 1, params, cache_dir) if n > 0 else None
        if before is not None and before.status == "done" and before.segments:
            last = before.segments[-1]
            prev = PrevDescription(text=last.text["ca"], end=last.end)
        ing = dataclasses.replace(prep.ing, video_id=prep.video_id)
        memory = _memory_before(prep, n, params, cache_dir)
        introduced = _introduced(prep, n, params, cache_dir)
        v4 = {}
        if config.ENGINE_V4:
            recent, last_said = _said_before(prep, n, params, cache_dir)
            v4 = {"recent": recent, "last_said": last_said}
        with profile.use(params.get("profile")):  # perfil de la petición (Breu/Extensa), None: el de siempre
            results, per_gap = await process_gaps(ing, prep.gaps_in(n), steps, prep.context, prev=prev, sem=sem,
                                                  cache_dir=cache_dir, memory=memory, speech=prep.speech,
                                                  span=prep.chunk_range(n), carry=n < prep.n_chunks - 1,
                                                  story_progressive=True,
                                                  last_pause_end=_last_pause_end(prep, n, params, cache_dir),
                                                  sheet_hint=ctx.with_introduced(ctx.vision_hint(prep.sheet), introduced),
                                                  names=tuple(ctx.writer_names(prep.sheet)),
                                                  fix=(lambda t: ctx.fix_names(t, prep.sheet, introduced))
                                                  if ctx.reliable(prep.sheet) else None, **v4)
        segments = _place(prep, results, cache_dir)
        if config.ENGINE_V4:  # un evento pendiente no se dice en un instante ya pasado (otro trozo pudo decirlo ya)
            segments = [x for x in segments if x.start >= prep.chunk_range(n)[0] - PAST_TOLERANCE_SECONDS]
        stages = {k: round(sum(g.get(k, 0.0) for g in per_gap), 3) for k in _STAGES}
        res = ChunkResult(n, start, end, "done", segments, None,
                          {"wall": round(time.perf_counter() - t0, 3), "stages": stages,
                           "n_gaps": len(per_gap), "n_segments": len(segments)}, memory.to_json())
        log.info("chunk %d [%.1f-%.1f s]: %d segmentos en %.2f s (vision %.2f, decide %.2f, write %.2f, speak %.2f)",
                 n, start, end, len(segments), res.timings["wall"], *(stages[k] for k in _STAGES))
    except Exception as exc:  # noqa: BLE001
        log.error("chunk %d falló: %s", n, _short_error(exc))
        res = ChunkResult(n, start, end, "failed", [], _short_error(exc),
                          {"wall": round(time.perf_counter() - t0, 3)})
    _write_json(_chunk_path(prep, n, cache_dir), {**res.to_json(), "params": _norm(params)})
    return res


def cached_segments(prep: Prepared, params: dict[str, Any], cache_dir: Path | None = None) -> list[StreamSegment]:
    """Segmentos de todos los trozos terminados en caché, ordenados por inicio."""
    out: list[StreamSegment] = []
    for n in range(prep.n_chunks):
        res = load_chunk(prep, n, params, cache_dir)
        if res is not None and res.status == "done":
            out += res.segments
    return sorted(out, key=lambda s: s.start)
