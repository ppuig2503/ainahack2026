"""Orquestación del pipeline completo (T14).

vídeo -> ingest -> huecos (+ Whisper opcional) -> por hueco: visión -> decisión
-> redacción -> voz -> Manifest (en caché).

Los pasos son enchufables (`Steps`): sin claves, con --offline o mientras T12/T13
no existan se usan los de `stubs.py`, y la lista de pasos simulados entra en
los parámetros de la caché para no mezclar manifiestos reales y simulados.

Fases: (1) visión de todos los huecos en paralelo, (2) decisión en serie (cada
hueco recibe como `prev` la última descripción realmente decidida) y (3)
redacción + voz en paralelo; todo limitado por `settings.max_concurrency`.

Uso:  python -m backend.app.pipeline.orchestrator data/videos/merli.mp4 [--offline] [--force] [--min-gap 2]
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import cache
from ..clients.aina import MissingAinaKeyError
from ..clients.gemini import MissingGeminiKeyError
from ..config import MIN_GAP_SECONDS, settings
from ..schemas import Manifest, Segment
from . import context as ctx
from . import stubs
from .decide import Decision, PrevDescription
from .gaps import Gap, find_gaps
from .ingest import ingest, probe_duration
from .vision import VisionResult
from .write import budget_words

log = logging.getLogger("descriu.pipeline")

PIPELINE_VERSION = 3
ATTEMPTS = 3
BACKOFF = 0.5  # s; se duplica en cada reintento (0,5 / 1 / 2)
NO_RETRY = (FileNotFoundError, MissingAinaKeyError, MissingGeminiKeyError)


@dataclass
class Steps:
    """Pasos enchufables. `vision(video, gap, context, frames_dir)` incluye la extracción de fotogramas."""

    vision: Callable[[Path, Gap, str, Path], VisionResult]
    decide: Callable[..., Decision]
    write: Callable[[VisionResult, Decision, int], str]
    speak: Callable[[str, float | None], Any]  # devuelve algo con .audio (WAV) y .duration
    transcribe: Callable[[Path], str] | None = None
    stubbed: list[str] = field(default_factory=list)


def _real_vision(video: Path, gap: Gap, context: str, frames_dir: Path, sheet_hint: str = "",
                 known_people: tuple[str, ...] = ()) -> VisionResult:
    from .vision import describe, extract_frames

    return describe(gap, extract_frames(video, gap, frames_dir), context, sheet_hint, known_people)


def _stub_vision(video: Path, gap: Gap, context: str, frames_dir: Path, sheet_hint: str = "",
                 known_people: tuple[str, ...] = ()) -> VisionResult:
    return stubs.vision_stub(gap)


def offline_steps() -> Steps:
    """Todo simulado y sin red (a diferencia de `default_steps(offline=True)`, que usa write/tts reales)."""
    return Steps(_stub_vision, stubs.decide_stub, stubs.write, functools.partial(stubs.speak, network=False),
                 None, ["decide", "speak", "transcribe", "vision", "write"])


def default_steps(offline: bool = False) -> Steps:
    stubbed: list[str] = []
    try:
        from .write import write
    except ImportError:
        write = stubs.write
        stubbed.append("write")
    try:
        from .tts import speak
    except ImportError:
        # --offline: sin red, el stub devuelve silencio en vez de llamar a Matxa.
        speak = functools.partial(stubs.speak, network=False) if offline else stubs.speak
        stubbed.append("speak")
    if settings.has_gemini_key and not offline:
        vision = _real_vision
    else:
        vision = _stub_vision
        stubbed.append("vision")
    if settings.has_aina_key and not offline:
        from .decide import decide
        from ..clients.aina import transcribe
    else:
        decide, transcribe = stubs.decide_stub, None
        stubbed += ["decide", "transcribe"]
    return Steps(vision, decide, write, speak, transcribe, sorted(stubbed))


async def _call(name: str, fn: Callable, *args, timing: dict[str, float] | None = None) -> Any:
    """Ejecuta `fn` en un hilo con reintentos y backoff exponencial; anota la latencia."""
    t0 = time.perf_counter()
    try:
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await asyncio.to_thread(fn, *args)
            except NO_RETRY:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt == ATTEMPTS:
                    raise
                delay = BACKOFF * 2 ** (attempt - 1)
                log.warning("%s: intento %d falló (%s); reintento en %.1f s", name, attempt, exc, delay)
                await asyncio.sleep(delay)
    finally:
        dt = time.perf_counter() - t0
        if timing is not None:
            timing[name] = round(timing.get(name, 0.0) + dt, 3)
        log.info("%s: %.2f s", name, dt)


_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _lock(video_id: str) -> asyncio.Lock:
    # Un candado por vídeo y por bucle de eventos (los tests crean varios bucles).
    key = (id(asyncio.get_running_loop()), video_id)
    return _locks.setdefault(key, asyncio.Lock())


async def process(video_path: str | Path, *, min_gap: float = MIN_GAP_SECONDS, offline: bool = False,
                  force: bool = False, steps: Steps | None = None,
                  cache_dir: Path | None = None) -> Manifest:
    """Manifest del vídeo; de la caché si es válido (salvo `force`)."""
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    steps = steps or default_steps(offline)
    video_id = video_path.stem
    sheet = await asyncio.to_thread(_sheet_for, video_id, video_path, steps, cache_dir)
    params = {"min_gap": min_gap, "stubbed": steps.stubbed, "pipeline_version": PIPELINE_VERSION,
              "sheet": ctx.sheet_digest(sheet)}
    if not force and (hit := cache.load(video_id, video_path, params, cache_dir)):
        return hit
    async with _lock(video_id):
        if not force and (hit := cache.load(video_id, video_path, params, cache_dir)):
            return hit  # otra petición lo acaba de generar
        manifest, timings = await _run(video_path, min_gap, steps, cache_dir, sheet)
        cache.save(manifest, video_path, params, timings, cache_dir)
        return manifest


def _sheet_for(video_id: str, video_path: Path, steps: Steps, cache_dir: Path | None) -> ctx.VideoSheet | None:
    """Ficha de contexto del vídeo (None si no hay o algo falla; nunca lanza)."""
    try:
        return ctx.load_or_build_sheet(video_id, video_path, probe_duration(video_path),
                                       use_gemini="vision" not in steps.stubbed, cache_dir=cache_dir)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s: sin ficha de contexto: %s", video_id, exc)
        return None


async def _run(video_path: Path, min_gap: float, steps: Steps, cache_dir: Path | None,
               sheet: ctx.VideoSheet | None = None) -> tuple[Manifest, dict[str, Any]]:
    t_start = time.perf_counter()
    totals: dict[str, float] = {}
    ing = await _call("ingest", ingest, video_path, cache_dir, timing=totals)
    out_dir = cache.video_dir(ing.video_id, cache_dir)

    async def transcribe() -> str:
        if steps.transcribe is None:
            return ""
        try:
            return await _call("transcribe", steps.transcribe, ing.audio_path, timing=totals)
        except Exception as exc:  # noqa: BLE001
            log.warning("transcribe falló, se sigue sin contexto: %s", exc)
            return ""

    gaps, context = await asyncio.gather(
        _call("gaps", find_gaps, ing.audio_path, ing.shots, min_gap, ing.duration, timing=totals),
        transcribe(),
    )
    log.info("%s: %d huecos (min_gap=%.1f s)", ing.video_id, len(gaps), min_gap)

    fix = (lambda t: ctx.fix_names(t, sheet, ())) if ctx.reliable(sheet) else None
    results, per_gap = await process_gaps(ing, gaps, steps, context, cache_dir=cache_dir,
                                           sheet_hint=ctx.vision_hint(sheet), names=tuple(ctx.writer_names(sheet)),
                                           fix=fix)
    segments = _build_segments(results, ing.video_id, ing.duration, out_dir)
    manifest = Manifest(video_id=ing.video_id, duration=ing.duration, segments=segments)

    for g in per_gap:
        for k, v in g.items():
            if k not in ("start", "end"):
                totals[k] = round(totals.get(k, 0.0) + v, 3)
    timings = {"total": round(time.perf_counter() - t_start, 3), "steps": totals, "gaps": per_gap,
               "n_gaps": len(gaps), "n_segments": len(segments)}
    log.info("%s: %d segmentos en %.2f s", ing.video_id, len(segments), timings["total"])
    return manifest, timings


async def process_gaps(ing: Any, gaps: list[Gap], steps: Steps, context: str = "", *,
                       prev: PrevDescription | None = None, sem: asyncio.Semaphore | None = None,
                       cache_dir: Path | None = None, sheet_hint: str = "", names: tuple[str, ...] = (),
                       known_people: tuple[str, ...] = (), people_out: list | None = None,
                       fix: Callable[[str], str] | None = None,
                       ) -> tuple[list[tuple[Gap, str, Any, Decision]], list[dict[str, Any]]]:
    """Visión (paralelo) -> decisión (serie, encadenando `prev`) -> redacción + voz (paralelo).

    Devuelve los resultados de los huecos que produjeron audio (la forma que espera
    `_build_segments`) y los tiempos por hueco. `sheet_hint` (visión) y `names` (redacción) vienen
    de la ficha de contexto; solo se pasan a los pasos si no están vacíos (igual que `known_people`,
    etiquetas de personas sin nombre de trozos anteriores). `people_out` recibe los `people` de todas las
    visiones; `fix` corrige el texto en catalán tras redactar y antes de la voz. `sem` permite compartir el límite de
    llamadas a modelos entre varios trozos; por defecto se crea uno propio.
    """
    out_dir = cache.video_dir(ing.video_id, cache_dir)
    if steps.vision is _real_vision:
        # Crear el cliente de Gemini antes de los hilos: si varios lo crean a la vez
        # (lru_cache no es atómico), los clientes sobrantes se cierran y fallan.
        from ..clients.gemini import get_client
        get_client()
    sem = sem or asyncio.Semaphore(settings.max_concurrency)
    per_gap: list[dict[str, Any]] = [{"start": g.start, "end": g.end} for g in gaps]
    fallback = [False] * len(gaps)

    async def see(i: int, gap: Gap) -> VisionResult:
        async with sem:
            try:
                kw: dict[str, Any] = {}
                if sheet_hint:
                    kw["sheet_hint"] = sheet_hint
                if known_people:
                    kw["known_people"] = tuple(known_people)
                vision_fn = functools.partial(steps.vision, **kw) if kw else steps.vision
                return await _call("vision", vision_fn, ing.video_path, gap, context,
                                   out_dir / "frames", timing=per_gap[i])
            except Exception as exc:  # noqa: BLE001
                log.warning("vision falló en hueco %d (%.2f s): %s; se usa el stub", i, gap.start, exc)
                fallback[i] = True
                return stubs.vision_stub(gap)

    visions = await asyncio.gather(*(see(i, g) for i, g in enumerate(gaps)))
    if people_out is not None:
        for v in visions:
            people_out += [p.model_dump() for p in getattr(v, "people", [])]

    decisions: list[Decision] = []
    for i, gap in enumerate(gaps):  # en serie: `prev` es la última descripción realmente decidida
        dec = await _decide(steps, gap, visions[i], context, prev, per_gap[i], fallback, i)
        decisions.append(dec)
        if dec.describe:
            prev = PrevDescription(text=visions[i].description, end=gap.end)

    async def finish(i: int, gap: Gap) -> tuple[Gap, str, Any, Decision] | None:
        if not decisions[i].describe:
            return None
        async with sem:
            return await _write_speak(steps, gap, visions[i], decisions[i], per_gap[i], i, names, fix)

    results = [r for r in await asyncio.gather(*(finish(i, g) for i, g in enumerate(gaps))) if r]
    return results, per_gap


async def _decide(steps: Steps, gap: Gap, vis: VisionResult, context: str,
                  prev: PrevDescription | None, timing: dict[str, float], fallback: list[bool],
                  i: int) -> Decision:
    """Decisión de un hueco; si falla se usa el stub y se marca para revisión."""
    try:
        dec = await _call("decide", steps.decide, gap, vis, context, prev, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("decide falló en hueco %d: %s; se usa el stub", i, exc)
        fallback[i] = True
        dec = stubs.decide_stub(gap, vis, context, prev)
    if fallback[i]:
        dec = dec.model_copy(update={"review": True})
    return dec


async def _write_speak(steps: Steps, gap: Gap, vis: VisionResult, dec: Decision,
                       timing: dict[str, float], i: int,
                       names: tuple[str, ...] = (),
                       fix: Callable[[str], str] | None = None) -> tuple[Gap, str, Any, Decision] | None:
    """Redacta y locuta; el texto devuelto es el realmente locutado (puede venir acortado)."""
    budget = budget_words(gap, dec.mode)
    max_seconds = gap.duration if dec.mode == "duck" else None
    try:
        write_fn = functools.partial(steps.write, names=names) if names else steps.write
        text = await _call("write", write_fn, vis, dec, budget, timing=timing)
        if not text.strip():
            log.info("write devolvió texto vacío en hueco %d: se omite", i)
            return None
        if fix is not None:
            try:
                text = fix(text)
            except Exception as exc:  # noqa: BLE001
                log.warning("fix_names falló en hueco %d: %s; se deja el texto sin cambiar", i, exc)
        audio = await _call("speak", steps.speak, text, max_seconds, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.error("write/speak falló en hueco %d: se descarta: %s", i, exc)
        return None
    spoken = getattr(audio, "text", None) or text
    return (gap, spoken, audio, dec) if spoken.strip() else None


def _build_segments(results: list, video_id: str, duration: float, out_dir: Path) -> list[Segment]:
    """Coloca los audios: recorta a hueco/siguiente segmento/final y escribe adN.wav."""
    results.sort(key=lambda r: r[0].start)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("ad*.wav"):
        old.unlink()
    segments: list[Segment] = []
    for k, (gap, text, audio, dec) in enumerate(results):
        start = round(gap.start, 3)
        end = min(start + float(audio.duration), duration)
        if k + 1 < len(results):
            end = min(end, results[k + 1][0].start)
        if dec.mode == "duck":
            end = min(end, gap.end)
        end = round(end, 3)
        if segments and start < segments[-1].end or end <= start:
            continue
        n = len(segments) + 1
        (out_dir / f"ad{n}.wav").write_bytes(audio.audio)
        segments.append(Segment(start=start, end=end, text={"ca": text.strip()},
                                audio_url=f"/media/{video_id}/ad{n}.wav",
                                confidence=min(1.0, max(0.0, float(dec.confidence))),
                                review=dec.review, mode=dec.mode))
    return segments


def _main() -> None:
    import argparse

    p = argparse.ArgumentParser(description="Pipeline completo de Descriu sobre un vídeo")
    p.add_argument("video", type=Path)
    p.add_argument("--offline", action="store_true", help="sin visión/decisión reales (stubs)")
    p.add_argument("--force", action="store_true", help="ignora la caché")
    p.add_argument("--min-gap", type=float, default=MIN_GAP_SECONDS)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    manifest = asyncio.run(process(args.video, min_gap=args.min_gap, offline=args.offline, force=args.force))
    print(manifest.model_dump_json(indent=2))
    meta = json.loads((cache.video_dir(manifest.video_id) / "meta.json").read_text())
    print(json.dumps({"params": meta["params"], "timings": {k: v for k, v in meta["timings"].items()
                                                              if k != "gaps"}}, indent=2))


if __name__ == "__main__":
    _main()
