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
from .config import MIN_GAP_SECONDS, settings
from .pipeline import context as ctx
from .pipeline.decide import PrevDescription
from .pipeline.gaps import Gap, find_gaps
from .pipeline.ingest import IngestResult, Shot, ingest
from .pipeline.orchestrator import PIPELINE_VERSION, Steps, _call, process_gaps
from .schemas import StreamSegment, stream_segment_id

log = logging.getLogger("descriu.chunks")

PREPARED_VERSION = 3  # la ficha guardada cambia de formato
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
    people: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"n": self.n, "start": self.start, "end": self.end, "status": self.status,
                "segments": [s.model_dump() for s in self.segments], "error": self.error,
                "timings": self.timings, "people": self.people}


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
            "shot_index": g.shot_index}


def _gap_from(d: dict) -> Gap:
    return Gap(d["start"], d["end"], _shot_from(d["shot"]), _shot_from(d["prev_shot"]), d["shot_index"])


def _prepared_key(video_path: Path, min_gap: float, steps: Steps) -> dict[str, Any]:
    return {"video": cache.fingerprint(video_path), "min_gap": min_gap,
            "transcribe": steps.transcribe is not None,
            "sheet_gemini": "vision" not in steps.stubbed, "version": PREPARED_VERSION}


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
                        ctx.VideoSheet.model_validate(data["sheet"]) if data.get("sheet") else None)
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def prepare(video_id: str, video_path: str | Path, *, min_gap: float = MIN_GAP_SECONDS, steps: Steps,
                  cache_dir: Path | None = None, chunk_seconds: float | None = None) -> Prepared:
    """Ingesta + huecos (+ transcripción) una sola vez por vídeo, con caché en prepared.json."""
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    chunk_seconds = chunk_seconds or settings.chunk_seconds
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
        gaps = list(gaps)
        log.info("%s: preparado, %d huecos (min_gap=%.1f s)", video_id, len(gaps), min_gap)
        _write_json(_dir(video_id, cache_dir) / "prepared.json", {
            "key": key, "duration": ing.duration, "audio_path": str(ing.audio_path),
            "shots": [_shot_to(s) for s in ing.shots], "gaps": [_gap_to(g) for g in gaps],
            "context": context, "sheet": sheet.model_dump() if sheet else None, "timings": totals})
        return Prepared(video_id, video_path, ing.duration, ing, gaps, context, chunk_seconds, sheet)


def params(prep: Prepared, steps: Steps, min_gap: float) -> dict[str, Any]:
    """Parámetros que invalidan la caché de los trozos."""
    return _norm({"video": cache.fingerprint(prep.video_path), "min_gap": min_gap, "stubbed": steps.stubbed,
                  "pipeline_version": PIPELINE_VERSION, "chunk_seconds": prep.chunk_seconds,
                  "context": bool(prep.context), "sheet": ctx.sheet_digest(prep.sheet)})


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
                          data.get("error"), data.get("timings", {}), list(data.get("people") or []))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    out = _dir(prep.video_id, cache_dir)
    if res.status == "done" and not all((out / Path(s.audio_url).name).is_file() for s in res.segments):
        return None  # falta algún audio: se vuelve a procesar
    return res


def _short_error(exc: BaseException) -> str:
    """Clase y mensaje de la excepción, sin rutas absolutas y acotado."""
    msg = re.sub(r"(?:/[^\s:'\"]+)+", lambda m: m.group(0).rsplit("/", 1)[-1], str(exc))
    return f"{type(exc).__name__}: {msg}"[:300]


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
            end = min(end, gap.end)
        end = round(end, 3)
        if end <= start:
            continue
        sid = stream_segment_id(start)
        wav = out / f"{sid}.wav"
        tmp = wav.with_name(wav.name + ".tmp")
        tmp.write_bytes(audio.audio)
        tmp.replace(wav)
        segments.append(StreamSegment(
            id=sid, start=start, end=end, text={"ca": text.strip()}, audio_url=f"/media/{prep.video_id}/{sid}.wav",
            confidence=min(1.0, max(0.0, float(dec.confidence))), review=dec.review, mode=dec.mode))
    return segments


KNOWN_PEOPLE_MAX = 8


def _memory(prep: Prepared, n: int, params: dict[str, Any],
            cache_dir: Path | None) -> tuple[list[str], list[str]]:
    """(personajes ya nombrados, etiquetas de personas sin nombre) de los trozos anteriores en caché."""
    texts: list[str] = []
    people: dict[str, None] = {}
    for k in range(n):
        res = load_chunk(prep, k, params, cache_dir)
        if res is not None and res.status == "done":
            texts += [s.text.get("ca", "") for s in res.segments]
            for p in res.people:
                if label := str(p.get("label", "")).strip():
                    people.pop(label, None)  # dedup conservando el orden de más reciente
                    people[label] = None
    introduced = ctx.introduced_names(prep.sheet, texts) if ctx.reliable(prep.sheet) else []
    return introduced, list(people)[-KNOWN_PEOPLE_MAX:]


def _introduced(prep: Prepared, n: int, params: dict[str, Any], cache_dir: Path | None) -> list[str]:
    """Personajes de la ficha ya nombrados en los trozos anteriores terminados en caché."""
    return _memory(prep, n, params, cache_dir)[0]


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
        introduced, known_people = _memory(prep, n, params, cache_dir)
        hint = ctx.with_introduced(ctx.vision_hint(prep.sheet), introduced)
        fix = (lambda t: ctx.fix_names(t, prep.sheet, introduced)) if ctx.reliable(prep.sheet) else None
        people: list[dict[str, Any]] = []
        results, per_gap = await process_gaps(ing, prep.gaps_in(n), steps, prep.context, prev=prev, sem=sem,
                                              cache_dir=cache_dir, sheet_hint=hint,
                                              names=tuple(ctx.writer_names(prep.sheet)),
                                              known_people=tuple(known_people), people_out=people, fix=fix)
        uniq = {p["label"]: p for p in people if p.get("label")}
        segments = _place(prep, results, cache_dir)
        stages = {k: round(sum(g.get(k, 0.0) for g in per_gap), 3) for k in _STAGES}
        res = ChunkResult(n, start, end, "done", segments, None,
                          {"wall": round(time.perf_counter() - t0, 3), "stages": stages,
                           "n_gaps": len(per_gap), "n_segments": len(segments)}, list(uniq.values()))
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
