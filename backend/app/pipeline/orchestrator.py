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
import dataclasses
import functools
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import cache
from ..clients.aina import MissingAinaKeyError
from ..clients.gemini import MissingGeminiKeyError
from .. import config, profile
from ..config import (DIALOGUE_CONTEXT, MIN_GAP_SECONDS, NAME_BIND_MIN_CONFIDENCE, NAME_MAX_ATTEMPTS,
                      NAMES_ENABLED, OPENING_MAX_WORDS, PAUSE_KEY_INTERVAL_SECONDS, PAUSE_MAX_WORDS,
                      PAUSE_MIN_INTERVAL_SECONDS, STORY_ENABLED, settings)
from ..schemas import Manifest, Segment
from . import context as ctx
from .card import ACTIVE, Card
from .card import apply_fix as ctx_apply_fix
from . import stubs
from .decide import HIGH_IMPORTANCE, MAX_IMPORTANCE, Decision, PrevDescription
from .dialogue import (DialogueLine, dialogue_regions, lines_in_window, lines_overlapping, regions_for,
                       regions_in_windows, transcribe_cached, transcribe_region)
from .gaps import Gap, detect_speech, find_gaps
from .ingest import ingest, probe_duration
from .lookback import add_lookback
from .memory import (VideoMemory, add_introduced, mark_introduced, merge_cast, people_hint, places_differ,
                     record_evidence, remember_said, repeats, remember_lines, remember_seen, same_text)
from .names import BINDING_KINDS, NameMention
from .opening import add_opening, opening_decision, with_setting
from .vision import VisionResult
from .write import LITERAL_PREFIX, budget_words, rewrite_strict, translate_literal

log = logging.getLogger("descriu.pipeline")

PIPELINE_VERSION = 17  # sin ENGINE_V4; con v4, PIPELINE_VERSION_V4 (usa `pipeline_version()`). 17: antirrepetición; 16: nombres estables entre bloques; 15: personajes (entradas, nombres de la historia, etiquetas fijas); 14: voz base 1.4, máx. 1.5; filtro de confianza; 13: voz base 1.15 y máximo 1.3 (TTS_BASE_SPEED); 12: ficha de contexto (nombres de personajes de los metadatos) en historia, visión y redacción; 11: 11: camino simple de los momentos clave (frase catalana de la historia, apertura de la historia, sin etiquetas ni uniones); 10: pausas clave en cortes de frase, kind, apertura determinista, reparto de la historia, STORY_RUNS; 9: pasada de historia (momentos clave, ambientación); 8: Gemini mira el vídeo de cada ventana; 7: motor de dos listas (eventos + huecos); 6: nombres de personajes
# 13 (ENGINE_V4): márgenes de entrada/cola en los huecos, huecos de 1,2 s, 3 palabras/s y etiquetas en huecos
# cortos, tipo de evento (acción/reacción primero), lugar solo al cambiar de escena, densidad objetivo y
# cobertura mínima, huecos largos encadenados y Gemini con razonamiento bajo y refuerzo.
PIPELINE_VERSION_V4 = 19  # 19: antirrepetición; 18: nombres estables entre bloques; 17: personajes (entradas, nombres de la historia, etiquetas fijas); 16: main con voz 1.4 y filtro de confianza; 15: apertura sin cortes ni rótulo de cadena; 14: micropausa y filtro de «X parla»; 13: motor v4
ATTEMPTS = 3
FIT_EPSILON = 1e-6  # s; tolerancia al comparar duración de audio y hueco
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
    # ¿son lugares distintos? (None: cadenas distintas = lugar distinto)
    places_differ: Callable[[str, str], bool] | None = None
    # reparto nuevo a partir del actual y de personas nuevas (None: el reparto no cambia)
    merge_cast: Callable[[list[str], list[str]], list[str]] | None = None
    # Whisper de un tramo (audio, inicio, fin) -> texto (None: sin diálogo con tiempos)
    transcribe_region: Callable[[Path, float, float], str] | None = None
    # ¿la frase solo dice cosas de la descripción? (None: sin verificación) y reescritura estricta
    factcheck: Callable[[VisionResult, str, list[str]], bool] | None = None
    rewrite: Callable[[VisionResult, Decision, int, str], str] | None = None
    # nombres: extract_names(textos) -> menciones; bind_name(video, línea, nombre, tipo, reparto, frames_dir)
    extract_names: Callable[[list[str]], list[NameMention]] | None = None
    bind_name: Callable[..., tuple[str | None, float]] | None = None
    # motor de eventos: events(video, ventana, medios de plano, diálogo, frames_dir) -> [Event] (None: sin motor)
    events: Callable[..., list] | None = None
    # pasada de historia: story(video, bloque, diálogo, resumen anterior, carpeta de trabajo) -> StoryBlock (None: sin ella)
    story: Callable[..., Any] | None = None
    # traducción literal al catalán de la descripción inglesa de un momento clave: translate(descripción, palabras)
    translate: Callable[[str, int], str] | None = None


def _real_vision(video: Path, gap: Gap, context: str, frames_dir: Path, sheet_hint: str = "") -> VisionResult:
    from .vision import describe, extract_frames

    return describe(gap, extract_frames(video, gap, frames_dir), context, sheet_hint)


def _stub_vision(video: Path, gap: Gap, context: str, frames_dir: Path, sheet_hint: str = "") -> VisionResult:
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
    dialogue = DIALOGUE_CONTEXT and settings.has_aina_key and not offline
    if settings.has_aina_key and not offline:
        from .decide import decide
        from ..clients.aina import transcribe
        if dialogue:
            transcribe = None  # el diálogo por tramos sustituye a la transcripción entera
    else:
        decide, transcribe = stubs.decide_stub, None
        stubbed += ["decide", "transcribe"]
    real_memory = not offline and settings.has_aina_key
    names = NAMES_ENABLED and dialogue and real_memory and vision is _real_vision
    from .factcheck import is_grounded
    from .names import bind_name, extract_names
    from .events import describe_events
    from .story import describe_story
    return Steps(vision, decide, write, speak, transcribe, sorted(stubbed),
                 places_differ if real_memory else None, merge_cast if real_memory else None,
                 transcribe_region if dialogue else None,
                 is_grounded if real_memory else None, rewrite_strict if real_memory else None,
                 extract_names if names else None, bind_name if names else None,
                 describe_events if vision is _real_vision else None,
                 describe_story if vision is _real_vision and STORY_ENABLED else None,
                 translate_literal if real_memory else None)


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


async def process(video_path: str | Path, *, min_gap: float | None = None, offline: bool = False,
                  force: bool = False, steps: Steps | None = None,
                  cache_dir: Path | None = None, profile_name: str | None = None) -> Manifest:
    """Manifest del vídeo; de la caché si es válido (salvo `force`).

    `profile_name` ("brief" | "extended", ver profile.py) cambia los ajustes del motor solo en esta ejecución
    y entra en los parámetros de la caché."""
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    steps = steps or default_steps(offline)
    min_gap = profile.min_gap_for(profile_name) if min_gap is None else min_gap
    video_id = video_path.stem
    sheet = await asyncio.to_thread(_sheet_for, video_id, video_path, steps, cache_dir)
    params = {"min_gap": min_gap, "stubbed": steps.stubbed, "pipeline_version": pipeline_version(), "tts_lufs": config.TTS_TARGET_LUFS, "tts_speed": config.TTS_BASE_SPEED,
              "engine": engine_mode(steps), "sheet": ctx.sheet_digest(sheet),
              **({"profile": profile_name} if profile_name else {})}
    if not force and (hit := cache.load(video_id, video_path, params, cache_dir)):
        return hit
    async with _lock(video_id):
        if not force and (hit := cache.load(video_id, video_path, params, cache_dir)):
            return hit  # otra petición lo acaba de generar
        with profile.use(profile_name):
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
    gaps = add_lookback(add_opening(list(gaps), ing), ing.shots)
    log.info("%s: %d huecos con apertura (min_gap=%.1f s)", ing.video_id, len(gaps), min_gap)

    speech = await _speech(ing, steps, totals)
    results, per_gap = await process_gaps(ing, gaps, steps, context, cache_dir=cache_dir, speech=speech,
                                         span=(0.0, ing.duration), sheet=sheet)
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


async def _speech(ing: Any, steps: Steps, totals: dict[str, float]) -> list[tuple[float, float]] | None:
    """Tramos de voz (memoizados tras `find_gaps`); None si no hay diálogo con tiempos."""
    if steps.transcribe_region is None:
        return None
    try:
        return await _call("gaps", detect_speech, ing.audio_path, timing=totals)
    except Exception as exc:  # noqa: BLE001
        log.warning("speech falló, se sigue sin diálogo: %s", exc)
        return None


async def _load_dialogue(ing: Any, gaps: list[Gap], steps: Steps, speech: list[tuple[float, float]] | None,
                         sem: asyncio.Semaphore, out_dir: Path,
                         span: tuple[float, float] | None = None,
                         windows: list[tuple[float, float]] = ()) -> list[DialogueLine]:
    """Transcribe (en paralelo, con caché) los tramos que miran las ventanas de estos huecos y,
    si hay detección de nombres, todos los del `span` (vídeo entero o rango del trozo)."""
    if speech is None or steps.transcribe_region is None:
        return []
    regions = dialogue_regions(speech)
    todo = regions_for(regions, gaps)
    todo += [r for r in regions_in_windows(regions, windows) if r not in todo]
    if span is not None and steps.extract_names is not None:
        todo = [r for r in regions if r in todo or (r[0] < span[1] and r[1] > span[0])]

    async def one(region: tuple[float, float]) -> DialogueLine | None:
        async with sem:
            return await asyncio.to_thread(transcribe_cached, steps.transcribe_region, ing.audio_path,
                                           out_dir, region)

    lines = [ln for ln in await asyncio.gather(*(one(r) for r in todo)) if ln]
    log.info("dialogue: %d/%d tramos con texto", len(lines), len(todo))
    return lines


def adopt_story_cast(memory: VideoMemory, story: Any) -> None:
    """El reparto global de la historia es el del vídeo desde el primer hueco (sin llamada por hueco)."""
    cast = list(getattr(story, "cast", None) or [])
    if cast:
        memory.cast, memory.cast_fixed = cast, True
    spelling = {" ".join(c.casefold().split()): c for c in memory.cast}
    for label, name, gender in list(getattr(story, "names", None) or []):
        known = spelling.get(" ".join(label.casefold().split()))
        if known is None:
            continue
        memory.names[known] = name
        if gender in ("m", "f"):
            memory.name_genders[name] = gender


def pipeline_version() -> int:
    """Versión del pipeline vigente (depende de ENGINE_V4, leído en tiempo de ejecución)."""
    return PIPELINE_VERSION_V4 if config.ENGINE_V4 else PIPELINE_VERSION


def engine_mode(steps: Steps) -> str:
    """"events" si está configurado y hay paso de eventos; si no, "gaps" (un hueco, una visión)."""
    return "events" if config.ENGINE_MODE == "events" and steps.events is not None else "gaps"


async def process_gaps(ing: Any, gaps: list[Gap], steps: Steps, context: str = "", *,
                       sheet: ctx.VideoSheet | None = None, sheet_hint: str = "", names: tuple[str, ...] = (),
                       fix: Callable[[str], str] | None = None, **kwargs: Any,
                       ) -> tuple[list[tuple[Gap, str, Any, Decision]], list[dict[str, Any]]]:
    """`_process_gaps` con la ficha de contexto activa.

    `sheet_hint` va a los prompts de Gemini (visión por hueco, eventos, historia), `names` a ALIA y `fix`
    corrige artículos/nombres cortos del texto catalán ya redactado (también el de la historia, que no
    pasa por ALIA). Con `sheet`, lo que falte se deriva de ella. Solo se pasan a los pasos si no están vacíos.
    """
    if sheet is not None:
        sheet_hint = sheet_hint or ctx.vision_hint(sheet)
        names = names or tuple(ctx.writer_names(sheet))
        fix = fix or ((lambda t: ctx.fix_names(t, sheet, ())) if ctx.reliable(sheet) else None)
    digest = hashlib.sha256(f"{sheet_hint}|{names}".encode()).hexdigest()[:12] if sheet_hint or names else ""
    card = Card(sheet_hint, tuple(names), fix, digest)
    token = ACTIVE.set(card)
    try:
        return await _process_gaps(ing, gaps, steps, context, **kwargs)
    finally:
        ACTIVE.reset(token)


async def _process_gaps(ing: Any, gaps: list[Gap], steps: Steps, context: str = "", *,
                        prev: PrevDescription | None = None, sem: asyncio.Semaphore | None = None,
                        cache_dir: Path | None = None, last_pause_end: float | None = None,
                        memory: VideoMemory | None = None,
                        speech: list[tuple[float, float]] | None = None,
                        span: tuple[float, float] | None = None, carry: bool = False, story: Any = None,
                        story_progressive: bool = False,
                        recent: tuple[float, ...] = (), last_said: float | None = None,
                        ) -> tuple[list[tuple[Gap, str, Any, Decision]], list[dict[str, Any]]]:
    """Visión -> decisión (serie, encadenando `prev`) -> redacción + voz (paralelo) -> modo por encaje.

    Devuelve los resultados de los huecos que produjeron audio (la forma que espera
    `_build_segments`) y los tiempos por hueco. `sem` permite compartir el límite de
    llamadas a modelos entre varios trozos; por defecto se crea uno propio.
    `last_pause_end` es el final de la última pausa anterior a estos huecos (para el
    intervalo mínimo entre pausas); el modo (duck/pausa/descartar) se fija al final,
    en orden de huecos, cuando se conoce la duración real del audio.
    `memory` (lugar, reparto y eventos pendientes) se actualiza EN SITIO: el llamador que
    encadena trozos lo guarda al terminar; sin él se empieza de cero.
    Con ENGINE_MODE="events" la visión es una llamada por ventana (pipeline/event_engine.py) y los
    huecos se rellenan con el planificador; la apertura y los huecos de ventanas cuya llamada falla
    siguen el camino por hueco. `carry`: quedan eventos para el trozo siguiente (streaming).
    `story` (pipeline/story.py): historia ya calculada; si falta y hay paso `steps.story`, se calcula (o se
    lee de la caché) la primera vez que hace falta y así se comparte entre trozos.
    `story_progressive` (streaming): solo se espera al primer bloque de historia; el resto va en segundo plano.
    `recent` y `last_said` (ENGINE_V4): inicios y fin de las AD ya dichas antes de estos huecos, para la
    densidad objetivo y la cobertura mínima del motor de eventos.
    """
    memory = memory if memory is not None else VideoMemory()
    out_dir = cache.video_dir(ing.video_id, cache_dir)
    from .events import describe_events
    if steps.vision is _real_vision or steps.events is describe_events:
        # Crear el cliente de Gemini antes de los hilos: si varios lo crean a la vez
        # (lru_cache no es atómico), los clientes sobrantes se cierran y fallan.
        from ..clients.gemini import get_client
        get_client()
    sem = sem or asyncio.Semaphore(settings.max_concurrency)
    dialogue_on = speech is not None and steps.transcribe_region is not None
    engine = None
    if engine_mode(steps) == "events" and (span or gaps):
        from .event_engine import EventEngine
        span = span or (min(g.start for g in gaps), max(g.end for g in gaps))
        if story is None and steps.story is not None:
            from .story import get_story
            story = await get_story(ing, steps, speech, span, out_dir, sem, story_progressive)
        engine = EventEngine(ing, steps, gaps, span, story)
    adopt_story_cast(memory, story)
    token = ACTIVE.set(dataclasses.replace(ACTIVE.get(), people=people_hint(memory)))
    try:
        return await _drafts_and_modes(ing, gaps, steps, context, prev, sem, out_dir, memory, speech, span, carry,
                                       story, engine, dialogue_on, last_pause_end, recent, last_said)
    finally:
        ACTIVE.reset(token)


async def _drafts_and_modes(ing: Any, gaps: list[Gap], steps: Steps, context: str, prev: PrevDescription | None,
                            sem: asyncio.Semaphore, out_dir: Path, memory: VideoMemory,
                            speech: list[tuple[float, float]] | None, span: tuple[float, float] | None,
                            carry: bool, story: Any, engine: Any, dialogue_on: bool,
                            last_pause_end: float | None, recent: tuple[float, ...], last_said: float | None,
                            ) -> tuple[list[tuple[Gap, str, Any, Decision]], list[dict[str, Any]]]:
    """Resto de `_process_gaps` con el reparto (`people_hint`) ya en la ficha activa."""
    lines = await _load_dialogue(ing, gaps, steps, speech, sem, out_dir, span,
                                 engine.windows if engine else [])
    per_window: list[dict[str, Any]] = []
    classic = gaps
    if engine:
        per_window = await engine.fetch(lines, sem, out_dir / "frames")
        classic = engine.classic_gaps()
    drafts, per_gap = await _gap_drafts(ing, classic, steps, context, prev, sem, out_dir, memory, lines,
                                        dialogue_on, span, story)
    by_start = {g.start: per_gap[i] for i, g in enumerate(classic)}
    _mark_drafts_introduced(memory, drafts, story)
    if engine:
        e_drafts, e_by_start = await engine.drafts(memory, prev, lines, context, dialogue_on, sem,
                                                   out_dir / "frames", speech, last_pause_end, carry,
                                                   recent=tuple(recent), last_said=last_said)
        drafts += e_drafts
        _mark_drafts_introduced(memory, e_drafts, story)
        by_start.update(e_by_start)
        per_gap += [*per_window, *e_by_start.values()]
    if config.ENGINE_V4:  # antirrepetición (v4)
        drafts = _drop_repeats(memory, drafts)
    results = await _assign_modes(drafts, steps, sem, per_gap_by_start=by_start, last_pause_end=last_pause_end)
    for gap, text, _audio, dec in sorted(results, key=lambda r: r[0].start) if config.ENGINE_V4 else ():
        remember_said(memory, text, dec.opening or dec.new_scene)
    return results, per_gap


def _drop_repeats(memory: VideoMemory, drafts: list["_Draft"]) -> list["_Draft"]:
    """Antirrepetición: en orden de tiempo, descarta la frase que repite algo ya dicho en la escena (también en
    trozos anteriores, por la memoria). La apertura y un cambio de escena no se descartan."""
    said = list(memory.said)
    kept: list[_Draft] = []
    for d in sorted(drafts, key=lambda d: d.gap.start):
        text = (getattr(d.audio, "text", None) or d.written).strip()
        if d.dec.opening or d.dec.new_scene:
            said = [text]
        elif (old := repeats(text, said)) is not None:
            log.info("antirrepetición: se descarta %r (ya dicho: %r)", text, old)
            continue
        else:
            said.append(text)
        kept.append(d)
    return kept


def _mark_drafts_introduced(memory: VideoMemory, drafts: list["_Draft"], story: Any) -> None:
    """Marca como presentadas las personas de los textos finales y, si se dijo la apertura, las de su ambientación."""
    mark_introduced(memory, [d.written for d in drafts])
    setting = getattr(story, "setting", None)
    if setting is not None and any(d.dec.opening for d in drafts):
        add_introduced(memory, *setting.people)


async def _gap_drafts(ing: Any, gaps: list[Gap], steps: Steps, context: str, prev: PrevDescription | None,
                      sem: asyncio.Semaphore, out_dir: Path, memory: VideoMemory, lines: list[DialogueLine],
                      dialogue_on: bool, span: tuple[float, float] | None,
                      story: Any = None) -> tuple[list["_Draft"], list[dict]]:
    """Camino por hueco: visión (paralelo) -> decisión (serie) -> redacción + voz (paralelo)."""
    per_gap: list[dict[str, Any]] = [{"start": g.start, "end": g.end} for g in gaps]
    fallback = [False] * len(gaps)
    mentions = await _extract_mentions(steps, memory, lines, span, per_gap[0] if per_gap else {})
    texts = [lines_in_window(lines, g.look_from if g.look_from is not None else g.start, g.end)
             if dialogue_on else context for g in gaps]

    async def see(i: int, gap: Gap) -> VisionResult:
        async with sem:
            try:
                hint = ACTIVE.get().hint
                vision_fn = functools.partial(steps.vision, sheet_hint=hint) if hint else steps.vision
                vis = await _call("vision", vision_fn, ing.video_path, gap, texts[i],
                                  out_dir / "frames", timing=per_gap[i])
                return with_setting(vis, story) if gap.opening else vis
            except Exception as exc:  # noqa: BLE001
                log.warning("vision falló en hueco %d (%.2f s): %s; se usa el stub", i, gap.start, exc)
                fallback[i] = True
                vis = stubs.vision_stub(gap)
                return with_setting(vis, story) if gap.opening else vis

    visions = await asyncio.gather(*(see(i, g) for i, g in enumerate(gaps)))

    decisions: list[Decision] = []
    for i, gap in enumerate(gaps):  # en serie: `prev` es la última descripción realmente decidida
        dec = await _decide(steps, gap, visions[i], texts[i], prev, per_gap[i], fallback, i)
        dec = await _track_memory(steps, memory, visions[i], dec, per_gap[i], i)
        if dialogue_on:
            await _update_names(steps, memory, ing, gap, mentions, out_dir / "frames", per_gap[i], sem)
        dec = _with_names(dec, memory, texts[i] if dialogue_on else "")
        decisions.append(dec)
        if dec.describe:
            prev = PrevDescription(text=visions[i].description, end=gap.end)

    async def finish(i: int, gap: Gap) -> _Draft | None:
        if not decisions[i].describe:
            return None
        async with sem:
            return await _write_speak(steps, gap, visions[i], decisions[i], per_gap[i], i)

    drafts = [d for d in await asyncio.gather(*(finish(i, g) for i, g in enumerate(gaps))) if d]
    return drafts, per_gap


async def _decide(steps: Steps, gap: Gap, vis: VisionResult, context: str,
                  prev: PrevDescription | None, timing: dict[str, float], fallback: list[bool],
                  i: int) -> Decision:
    """Decisión de un hueco; si falla se usa el stub y se marca para revisión."""
    if gap.opening:
        return opening_decision()
    try:
        dec = await _call("decide", steps.decide, gap, vis, context, prev, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("decide falló en hueco %d: %s; se usa el stub", i, exc)
        fallback[i] = True
        dec = stubs.decide_stub(gap, vis, context, prev)
    if fallback[i]:
        dec = dec.model_copy(update={"review": True})
    return dec


async def _scene_changed(steps: Steps, memory: VideoMemory, vis: VisionResult,
                         timing: dict[str, float]) -> bool:
    """Lugar distinto del guardado: cadenas iguales = mismo; si difieren, pregunta a CatDecide."""
    if not (memory.place and vis.place) or same_text(memory.place, vis.place):
        return False
    if steps.places_differ is None:
        return True
    try:
        return await _call("decide", steps.places_differ, memory.place, vis.place, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("places_differ falló (%s): se trata como el mismo lugar", exc)
        return False


async def _update_cast(steps: Steps, memory: VideoMemory, vis: VisionResult,
                       timing: dict[str, float], force: bool = False) -> None:
    """Añade al reparto las personas nunca vistas (una llamada a ALIA solo si hay alguna).

    `force` ignora `cast_fixed`: una entrada de personaje nueva entra en el reparto aunque venga de la historia."""
    new = [p for p in vis.people if p not in memory.seen]
    if (memory.cast_fixed and not force) or not new or steps.merge_cast is None:
        return
    try:
        memory.cast = await _call("write", steps.merge_cast, list(memory.cast), new, timing=timing)
        memory.seen = remember_seen(memory.seen, new)
    except Exception as exc:  # noqa: BLE001
        log.warning("merge_cast falló (%s): el reparto no cambia", exc)


async def _track_memory(steps: Steps, memory: VideoMemory, vis: VisionResult, dec: Decision,
                        timing: dict[str, float], i: int) -> Decision:
    """Cambio de escena (fuerza describir), lugar y reparto; la decisión lleva el reparto a `write`."""
    if not dec.opening and await _scene_changed(steps, memory, vis, timing):
        log.info("hueco %d: cambio de lugar %r -> %r", i, memory.place, vis.place)
        dec = dec.model_copy(update={"describe": True, "new_scene": True,
                                     "importance": max(dec.importance, HIGH_IMPORTANCE)})
    if vis.place and (dec.opening or dec.new_scene or not memory.place):
        memory.place = vis.place
    if dec.describe:
        await _update_cast(steps, memory, vis, timing)
    return dec.model_copy(update={"cast": list(memory.cast)})


async def _bind_mention(steps: Steps, memory: VideoMemory, ing: Any, line: DialogueLine,
                        mention: NameMention, frames_dir: Path, timing: dict[str, float]) -> None:
    """Pregunta a Gemini a qué etiqueta corresponde el nombre y apunta la evidencia."""
    try:
        label, conf = await _call("vision", steps.bind_name, ing.video_path, line, mention.name,
                                  mention.kind, list(memory.cast), frames_dir, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("bind_name falló (%s): se ignora %s", exc, mention.name)
        return
    log.info("nombre %r (%s, %.2f s) -> %r (confianza %.2f)", mention.name, mention.kind, line.start, label, conf)
    if label is None:
        memory.name_misses[mention.name] = memory.name_misses.get(mention.name, 0) + 1
    elif conf >= NAME_BIND_MIN_CONFIDENCE:
        record_evidence(memory, label, mention.name)


async def _extract_mentions(steps: Steps, memory: VideoMemory, lines: list[DialogueLine],
                            span: tuple[float, float] | None,
                            timing: dict[str, float]) -> list[tuple[DialogueLine, NameMention]]:
    """Una sola llamada a ALIA con las líneas nuevas del span; devuelve (línea, mención) que sirven para lazar."""
    if steps.extract_names is None or steps.bind_name is None or span is None:
        return []
    fresh = [ln for ln in lines_overlapping(lines, *span) if ln.start not in memory.name_lines]
    if not fresh:
        return []
    try:
        found = await _call("write", steps.extract_names, [ln.text for ln in fresh], timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("extract_names falló (%s): sin nombres en este trozo", exc)
        return []
    log.info("nombres extraídos de %d líneas: %s", len(fresh), [(m.name, m.kind) for m in found])
    return [(fresh[m.index], m) for m in found if m.kind in BINDING_KINDS]


async def _update_names(steps: Steps, memory: VideoMemory, ing: Any, gap: Gap,
                        mentions: list[tuple[DialogueLine, NameMention]], frames_dir: Path,
                        timing: dict[str, float], sem: asyncio.Semaphore) -> None:
    """Menciones de líneas anteriores al final del hueco aún no vistas -> evidencia por etiqueta."""
    if not mentions or not memory.cast:
        return
    due = [(ln, m) for ln, m in mentions if ln.start < gap.end and ln.start not in memory.name_lines]
    memory.name_lines = remember_lines(memory.name_lines, sorted({ln.start for ln, _ in due}))
    todo = [(ln, m) for ln, m in due if memory.name_misses.get(m.name, 0) < NAME_MAX_ATTEMPTS]

    async def one(ln: DialogueLine, m: NameMention) -> None:
        async with sem:
            await _bind_mention(steps, memory, ing, ln, m, frames_dir, timing)

    await asyncio.gather(*(one(ln, m) for ln, m in todo))


def _with_names(dec: Decision, memory: VideoMemory, dialogue: str) -> Decision:
    """Decisión con el diálogo y los nombres activos de etiquetas del reparto; marca los recién presentados."""
    names = {label: n for label, n in memory.names.items() if label in memory.cast}
    new = [n for n in names.values() if n not in memory.introduced]
    if dec.describe:
        memory.introduced = [*memory.introduced, *new]
    genders = {n: g for n, g in memory.name_genders.items() if n in names.values()}
    return dec.model_copy(update={"dialogue": dialogue, "names": names, "new_names": new if dec.describe else [],
                                  "name_genders": genders})


@dataclass
class _Draft:
    """Redacción y voz de un hueco antes de fijar su modo."""

    gap: Gap
    vis: VisionResult
    dec: Decision
    written: str
    audio: Any
    fits: bool
    pause: bool = False  # pausa pedida por el planificador de eventos: ya redactada para pausa
    key: bool = False  # momento clave de la historia: su pausa solo exige PAUSE_KEY_INTERVAL_SECONDS


async def _grounded(steps: Steps, vis: VisionResult, text: str, dec: Decision,
                    timing: dict[str, float]) -> bool:
    """Veredicto del fact check; si CatDecide falla se da por buena la frase."""
    try:
        return await _call("decide", steps.factcheck, vis, text, list(dec.cast), timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("factcheck falló (%s): se mantiene la frase", exc)
        return True


ctx_fix = ctx_apply_fix


async def _checked_write(steps: Steps, vis: VisionResult, dec: Decision, budget: int,
                         timing: dict[str, float], where: str) -> str:
    """Redacta, verifica y corrige nombres con la ficha (ver `_verified_write`)."""
    return ctx_fix(await _verified_write(steps, vis, dec, budget, timing, where))


async def _verified_write(steps: Steps, vis: VisionResult, dec: Decision, budget: int,
                          timing: dict[str, float], where: str) -> str:
    """Redacta y verifica; si no es fiel reescribe una vez y, si sigue fallando, devuelve ''."""
    names = ACTIVE.get().names
    write_fn = functools.partial(steps.write, names=names) if names else steps.write
    text = await _call("write", write_fn, vis, dec, budget, timing=timing)
    if (steps.factcheck is None or dec.opening or not text.strip()
            or text.startswith(LITERAL_PREFIX)):
        return text
    if await _grounded(steps, vis, text, dec, timing):
        log.info("factcheck %s: ok: %s", where, text)
        return text
    log.info("factcheck %s: NO fiel (%s); se reescribe", where, text)
    rewrite = steps.rewrite or rewrite_strict
    try:
        again = await _call("write", rewrite, vis, dec, budget, text, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("factcheck %s: la reescritura falló (%s): se descarta", where, exc)
        return ""
    if again.strip() and await _grounded(steps, vis, again, dec, timing):
        log.info("factcheck %s: reescritura ok: %s", where, again)
        return again
    if dec.key:  # un momento clave no se pierde por una etiqueta mal puesta: último intento sin etiquetas
        plain = dec.model_copy(update={"cast": [], "names": {}, "new_names": []})
        try:
            last = await _call("write", rewrite, vis, plain, budget, again or text, timing=timing)
        except Exception as exc:  # noqa: BLE001
            log.warning("factcheck %s: el intento sin etiquetas falló (%s)", where, exc)
            return ""
        if last.strip():  # sale de lo que Gemini vio en el vídeo: se dice aunque CatDecide dude
            log.info("factcheck %s: momento clave sin etiquetas (%s): %s", where, "fiel" if await _grounded(
                steps, vis, last, plain, timing) else "sin confirmar", last)
            return last
    log.info("factcheck %s: la reescritura tampoco es fiel: se descarta", where)
    return ""


def _fit_seconds(gap: Gap, dec: Decision) -> float | None:
    """Límite que se pasa a `speak`: el hueco, salvo en una apertura demasiado corta para intentarlo."""
    if dec.opening and gap.duration < MIN_GAP_SECONDS:
        return None
    return gap.duration


async def _write_speak(steps: Steps, gap: Gap, vis: VisionResult, dec: Decision,
                       timing: dict[str, float], i: int) -> _Draft | None:
    """Redacta y locuta pensando en el hueco (duck); el texto locutado puede venir acortado."""
    budget = OPENING_MAX_WORDS if dec.opening else budget_words(gap, "duck")
    try:
        text = await _checked_write(steps, vis, dec, budget, timing, f"hueco {i}")
        if not text.strip():
            log.info("write devolvió texto vacío (o descartado) en hueco %d: se omite", i)
            return None
        audio = await _call("speak", steps.speak, text, _fit_seconds(gap, dec), timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.error("write/speak falló en hueco %d: se descarta: %s", i, exc)
        return None
    if not (getattr(audio, "text", None) or text).strip():
        return None
    return _Draft(gap, vis, dec, text, audio, float(audio.duration) <= gap.duration + FIT_EPSILON)


def pause_allowed(dec: Decision, start: float, last_pause_end: float | None, key: bool = False) -> bool:
    """Una pausa exige importancia máxima y PAUSE_MIN_INTERVAL_SECONDS desde la última (un momento
    clave, solo PAUSE_KEY_INTERVAL_SECONDS)."""
    if dec.importance != MAX_IMPORTANCE or not profile.pauses_allowed():
        return False
    interval = PAUSE_KEY_INTERVAL_SECONDS if key else PAUSE_MIN_INTERVAL_SECONDS
    return last_pause_end is None or start - last_pause_end >= interval


def micro_pause_allowed(d: "_Draft", last_pause_end: float | None) -> bool:
    """(v4) Micropausa: el audio ya hecho no cabe en el hueco pero es corto e importante; el vídeo se para
    mientras se dice en vez de descartarlo (ver MICRO_PAUSE_* en config)."""
    if not config.ENGINE_V4 or d.key or d.dec.opening or not profile.micro_pauses_allowed():
        return False
    if d.dec.importance < config.MICRO_PAUSE_MIN_IMPORTANCE or float(d.audio.duration) > profile.micro_pause_max_seconds():
        return False
    return last_pause_end is None or d.gap.start - last_pause_end >= profile.micro_pause_interval()


async def _pause_audio(steps: Steps, d: _Draft, sem: asyncio.Semaphore, timing: dict[str, float]) -> Any:
    """Voz de la pausa: la apertura reutiliza su texto; el resto se redacta con PAUSE_MAX_WORDS."""
    text = d.written
    async with sem:
        if not d.dec.opening and not (d.key and config.KEY_PATH == "simple"):
            text = await _checked_write(steps, d.vis, d.dec, PAUSE_MAX_WORDS, timing, "pausa")
            if not text.strip():
                raise ValueError("frase descartada por el fact check")
        return await _call("speak", steps.speak, text, None, timing=timing)


async def _assign_modes(drafts: list[_Draft], steps: Steps, sem: asyncio.Semaphore,
                        per_gap_by_start: dict[float, dict[str, float]],
                        last_pause_end: float | None) -> list[tuple[Gap, str, Any, Decision]]:
    """Modo por encaje, en orden de huecos: cabe -> duck; no cabe y se permite -> pausa; si no, se descarta."""
    results = []
    last_key_end = last_pause_end  # los momentos clave llevan su propia cuenta de pausas
    for d in sorted(drafts, key=lambda d: d.gap.start):
        spoken = getattr(d.audio, "text", None) or d.written
        if d.pause:
            if pause_allowed(d.dec, d.gap.start, last_key_end if d.key else last_pause_end, d.key):
                last_pause_end = d.gap.start + float(d.audio.duration)
                last_key_end = last_pause_end if d.key else last_key_end
                results.append((d.gap, spoken, d.audio, d.dec.model_copy(update={"mode": "pause"})))
            continue
        if d.fits:
            results.append((d.gap, spoken, d.audio, d.dec.model_copy(update={"mode": "duck"})))
            continue
        if micro_pause_allowed(d, last_pause_end):
            last_pause_end = d.gap.start + float(d.audio.duration)
            results.append((d.gap, spoken, d.audio, d.dec.model_copy(update={"mode": "pause"})))
            continue
        if not pause_allowed(d.dec, d.gap.start, last_key_end if d.key else last_pause_end, d.key):
            log.info("hueco %.2f s: el audio (%.1f s) no cabe en %.1f s y no se permite pausa: se descarta",
                     d.gap.start, d.audio.duration, d.gap.duration)
            continue
        try:
            audio = await _pause_audio(steps, d, sem, per_gap_by_start.get(d.gap.start, {}))
        except Exception as exc:  # noqa: BLE001
            log.error("pausa falló en hueco %.2f s: se descarta: %s", d.gap.start, exc)
            continue
        text = (getattr(audio, "text", None) or d.written).strip()
        if not text:
            continue
        last_pause_end = d.gap.start + float(audio.duration)
        last_key_end = last_pause_end if d.key else last_key_end
        results.append((d.gap, text, audio, d.dec.model_copy(update={"mode": "pause"})))
    return results


def warn_if_clipped(gap: Gap, audio: Any, dec: Decision) -> None:
    """Con el modo por encaje un duck nunca debería recortar audio; si lo hace, que se vea."""
    if dec.mode == "duck" and float(audio.duration) > gap.duration + FIT_EPSILON:
        log.warning("duck en %.2f s recorta audio (%.2f s > hueco %.2f s)", gap.start, audio.duration, gap.duration)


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
            warn_if_clipped(gap, audio, dec)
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
    p.add_argument("--min-gap", type=float, default=None)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    manifest = asyncio.run(process(args.video, min_gap=args.min_gap, offline=args.offline, force=args.force))
    print(manifest.model_dump_json(indent=2))
    meta = json.loads((cache.video_dir(manifest.video_id) / "meta.json").read_text())
    print(json.dumps({"params": meta["params"], "timings": {k: v for k, v in meta["timings"].items()
                                                              if k != "gaps"}}, indent=2))


if __name__ == "__main__":
    _main()
