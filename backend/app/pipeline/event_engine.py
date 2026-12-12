"""Motor de dos listas dentro del orquestador (ENGINE_MODE="events").

`EventEngine` hace de pegamento: pide los eventos de cada ventana a Gemini (lista 1), construye los
huecos (lista 2), llama al planificador puro (`scheduler_ad.schedule`) y para cada (hueco, eventos)
elegido sigue la cadena de siempre: decidir (CatDecide + memoria de lugar y reparto), redactar,
verificar y locutar. El modo (duck/pausa/descartar) lo fija luego `_assign_modes`.
La apertura y los huecos de las ventanas cuya llamada de eventos falla siguen el camino por hueco.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from pathlib import Path
from typing import Any

from .. import config, profile
from ..config import EVENT_WINDOW_SECONDS, KEY_PAUSE_COMBINED_WORDS, PAUSE_MAX_WORDS
from .decide import MAX_IMPORTANCE, Decision, PrevDescription
from .dialogue import DialogueLine, lines_in_window
from .events import Event, format_dialogue
from .gaps import Gap, _main_shot
from .card import apply_fix
from .key_simple import key_text
from .lookback import shot_mids
from .memory import VideoMemory, add_introduced, same_text
from .orchestrator import (FIT_EPSILON, Steps, _call, _checked_write, _decide, _Draft, _track_memory, _update_cast,
                           _with_names, _write_speak)
from .write import budget_words, personalize
from .scheduler_ad import Assignment, Slot, density, schedule, split_long_slots
from .story import dedupe_against_key
from .vision import VisionResult

log = logging.getLogger("descriu.pipeline")

Window = tuple[float, float]


def split_windows(span: Window, size: float = EVENT_WINDOW_SECONDS) -> list[Window]:
    """Ventanas contiguas e iguales de ~`size` s que cubren `span` (una sola si cabe)."""
    length = max(span[1] - span[0], 0.0)
    n = max(1, round(length / size))
    step = length / n
    return [(round(span[0] + k * step, 3), round(span[0] + (k + 1) * step, 3)) for k in range(n)]


def event_vision(events: tuple[Event, ...]) -> VisionResult:
    """Visión sintética para la cadena de redacción: las descripciones de los eventos, en orden."""
    sentences = [_sentence(e) for e in events]
    texts = [e.on_screen_text for e in sorted(events, key=lambda e: -e.importance) if e.on_screen_text]
    people = list(dict.fromkeys(p for e in events for p in e.people))
    place = next((e.place for e in reversed(events) if e.place), "")
    return VisionResult(description=" ".join(sentences), on_screen_text=texts[0] if texts else "",
                        place=place, people=people)


def _sentence(e: Event) -> str:
    """Descripción del evento terminada en punto, con sus expresiones visibles si las hay."""
    text = e.description if e.description.endswith((".", "!", "?")) else e.description + "."
    if e.visible_expressions:
        text += f" Visible: {', '.join(e.visible_expressions)}."
    return text


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def downgrade_introduced(events: list[Event], memory: VideoMemory) -> list[Event]:
    """Una persona se presenta una sola vez: la entrada («entrance») cuyas personas ya están presentadas
    (memory.introduced_people, memory.introduced o una presentada antes en esta misma lista) pasa a "action".

    La importancia vuelve a la que dio Gemini (`gemini_importance`; la subida a >= 2 era por ser una entrada)."""
    known = {_fold(x) for x in [*memory.introduced_people, *memory.introduced]}
    out: list[Event] = []
    for e in sorted(events, key=lambda e: e.t):
        if e.kind == "entrance" and e.people and all(_fold(p) in known for p in e.people):
            given = e.gemini_importance if e.gemini_importance >= 0 else e.importance
            e = dataclasses.replace(e, kind="action", importance=given, gemini_importance=-1)
        elif e.kind == "entrance":
            known.update(_fold(p) for p in e.people)
        out.append(e)
    return out


def pause_gap(ing: Any, at: float, events: tuple[Event, ...]) -> Gap:
    """Hueco de longitud cero en `at` (plano que lo contiene) para una pausa; mira atrás desde el evento."""
    shots = ing.shots
    idx = next((i for i, s in enumerate(shots) if s.start <= at < s.end), max(len(shots) - 1, 0))
    return Gap(round(at, 3), round(at, 3), shots[idx], shots[idx - 1] if idx > 0 else None, idx,
               look_from=round(max(0.0, min(e.t for e in events)), 3))


class EventEngine:
    """Estado de una llamada a `process_gaps` en modo eventos."""

    def __init__(self, ing: Any, steps: Steps, gaps: list[Gap], span: Window, story: Any = None) -> None:
        self.ing, self.steps, self.span, self.story = ing, steps, span, story
        self.windows = split_windows(span)
        self.opening = [g for g in gaps if g.opening]
        self.gaps = [g for g in gaps if not g.opening]
        self.results: list[list[Event] | None] = [None] * len(self.windows)
        self.misc: dict[str, float] = {"start": span[0], "end": span[1]}

    def window_of_gap(self, gap: Gap) -> int:
        """Índice de la ventana que contiene el inicio del hueco (acotado)."""
        return max((i for i, w in enumerate(self.windows) if w[0] <= gap.start + 1e-6), default=0)

    async def fetch(self, lines: list[DialogueLine], sem: asyncio.Semaphore, frames_dir: Path) -> list[dict]:
        """Una llamada de eventos por ventana (en paralelo). Devuelve los tiempos por ventana."""
        timings = [{"start": w[0], "end": w[1]} for w in self.windows]

        async def one(i: int, w: Window) -> None:
            mids = shot_mids(self.ing.shots, *w)
            async with sem:
                try:
                    self.results[i] = await _call("vision", self.steps.events, self.ing.video_path, w, mids,
                                                  format_dialogue(lines, *w), frames_dir, timing=timings[i])
                except Exception as exc:  # noqa: BLE001
                    log.warning("events falló en ventana %.1f-%.1f s: %s; sus huecos van por hueco", *w, exc)
                    self.results[i] = None

        await asyncio.gather(*(one(i, w) for i, w in enumerate(self.windows)))
        log.info("events: %s eventos por ventana", [None if r is None else len(r) for r in self.results])
        return [*timings, self.misc]

    def _failed(self, gap: Gap) -> bool:
        return self.results[self.window_of_gap(gap)] is None

    def classic_gaps(self) -> list[Gap]:
        """Apertura y huecos de ventanas sin eventos: van por el camino por hueco."""
        return sorted([*self.opening, *(g for g in self.gaps if self._failed(g))], key=lambda g: g.start)

    def slot_gaps(self) -> dict[float, Gap]:
        """Un `Gap` por hueco con clave su inicio. Con ENGINE_V4 los largos se parten en subhuecos
        encadenados (`split_long_slots`); la clave es el inicio del subhueco, como en `_chain`."""
        parents = [g for g in self.gaps if not self._failed(g)]
        if not config.ENGINE_V4:
            return {g.start: g for g in parents}
        cuts = [s.start for s in self.ing.shots[1:]]
        out: dict[float, Gap] = {}
        for slot in split_long_slots([Slot(g.start, g.end) for g in parents], cuts):
            parent = next(g for g in parents if g.start - 1e-6 <= slot.start < g.end + 1e-6)
            out[slot.start] = _sub_gap(parent, slot, self.ing.shots)
        return out

    def new_events(self) -> list[Event]:
        """Eventos de las ventanas con respuesta (sin los que cubre la apertura ni los que repiten un
        momento clave) más los momentos clave de la historia en este tramo."""
        opening_end = max((g.end for g in self.opening), default=float("-inf"))
        window = [e for r in self.results if r for e in r if e.t > opening_end]
        key = self.story.key_events(self.span) if self.story is not None else []
        return sorted([*dedupe_against_key(window, key), *(e for e in key if e.t > opening_end)],
                      key=lambda e: e.t)

    async def mark_scenes(self, memory: VideoMemory, pending: list[Event], new: list[Event]) -> list[Event]:
        """Marca `scene_start` en los eventos nuevos cuyo lugar difiere (CatDecide) del anterior."""
        place = pending[-1].place if pending and pending[-1].place else memory.place
        out: list[Event] = []
        for e in new:
            changed = False
            if place and e.place and not same_text(place, e.place):
                changed = await _differs(self.steps, place, e.place, self.misc)
            if e.place and (changed or not place):
                place = e.place
            out.append(dataclasses.replace(e, scene_start=changed))
        return [*pending, *out]

    async def drafts(self, memory: VideoMemory, prev: PrevDescription | None, lines: list[DialogueLine],
                     context: str, dialogue_on: bool, sem: asyncio.Semaphore, frames_dir: Path,
                     speech: list[Window] | None, last_pause_end: float | None,
                     carry: bool, recent: tuple[float, ...] = (),
                     last_said: float | None = None) -> tuple[list[_Draft], dict[float, dict]]:
        """Planifica, decide en serie y redacta + locuta en paralelo. Devuelve los borradores y tiempos por inicio.

        `recent` (inicios de las AD de trozos anteriores) y `last_said` (fin de la última) solo cuentan con
        ENGINE_V4 (densidad y cobertura); sin `last_said` se toma `prev` o, si no, el inicio del tramo.
        """
        slot_gaps = self.slot_gaps()
        pending = [Event.from_dict(d) for d in memory.pending]
        events = downgrade_introduced(await self.mark_scenes(memory, pending, self.new_events()), memory)
        if last_said is None:
            last_said = prev.end if prev else self.span[0]
        plan = schedule(events, [Slot(g.start, g.end) for g in slot_gaps.values()], speech,
                        last_pause_end=last_pause_end, span_end=self.span[1], carry=carry,
                        last_said=last_said, recent=recent)
        memory.pending = [e.to_dict() for e in plan.pending]
        log.info("events: %d eventos -> %d asignaciones, %d pendientes", len(events), len(plan.assignments),
                 len(plan.pending))
        return await self._chain(plan.assignments, slot_gaps, memory, prev, lines, context, dialogue_on, sem,
                                 recent, last_said)

    async def _introduce(self, dec: Decision, a: Assignment, memory: VideoMemory, timing: dict[str, float],
                         i: int) -> Decision:
        """Si se describe una entrada de personaje: sus personas pasan a presentadas y las nuevas (aunque el
        reparto venga de la historia) entran en el reparto con una etiqueta fija que se reutilizará."""
        people = list(dict.fromkeys(p for e in a.events if e.kind == "entrance" for p in e.people))
        if not (dec.describe and people):
            return dec
        add_introduced(memory, *people)
        cast = {_fold(c) for c in memory.cast}
        new = [p for p in people if _fold(p) not in cast]
        if new:
            await _update_cast(self.steps, memory, VisionResult(description="", people=new), timing, force=True)
            dec = dec.model_copy(update={"cast": list(memory.cast)})
        return dec

    async def _chain(self, assignments: list[Assignment], slot_gaps: dict[float, Gap], memory: VideoMemory,
                     prev: PrevDescription | None, lines: list[DialogueLine], context: str,
                     dialogue_on: bool, sem: asyncio.Semaphore, recent: tuple[float, ...] = (),
                     last_said: float | None = None) -> tuple[list[_Draft], dict[float, dict]]:
        fallback = [False] * len(assignments)
        starts = list(recent)  # inicios de las AD ya decididas (densidad, v4)
        events_of = [a.events for a in assignments]
        items: list[tuple[Gap, VisionResult, Any, dict, bool, bool]] = []
        for i, a in enumerate(assignments):
            gap = pause_gap(self.ing, a.slot.start, a.events) if a.slot.pause else slot_gaps[a.slot.start]
            vis = event_vision(a.events)
            text = lines_in_window(lines, *_dialogue_window(gap)) if dialogue_on else context
            timing: dict[str, Any] = {"start": gap.start, "end": gap.end}
            key = any(e.key for e in a.events)
            if key:
                dec = key_decision()
            elif config.DECIDE_MODE == "gemini":  # solo Gemini: lo elegido por el planificador se dice
                dec = gemini_decision(a)
            else:
                dec = await _decide(self.steps, gap, vis, text, prev, timing, fallback, i)
            if config.ENGINE_V4 and not key and config.DECIDE_MODE == "both":  # antes de la memoria: si se fuerza, el reparto se actualiza
                dec = _enforce_coverage(dec, a, gap, starts, last_said)
            if not (key and config.KEY_PATH == "simple"):  # el momento clave simple no pasa por decisión de reparto
                dec = await _track_memory(self.steps, memory, vis, dec, timing, i)
                dec = await self._introduce(dec, a, memory, timing, i)
            else:  # solo etiquetas y nombres del reparto (sin llamadas): se aplican a la frase de la historia
                dec = dec.model_copy(update={"cast": list(memory.cast)})
            dec = _with_names(dec, memory, text if dialogue_on else "")
            if dec.describe:
                starts.append(gap.start)
                last_said = gap.end
                dec = dec.model_copy(update={"importance": max(dec.importance, *(e.importance for e in a.events))})
                prev = PrevDescription(text=vis.description, end=gap.end)
            items.append((gap, vis, dec, timing, a.slot.pause, key))

        async def finish(i: int, item: tuple) -> _Draft | None:
            gap, vis, dec, timing, pause, key = item
            if not dec.describe:
                return None
            async with sem:
                if key and config.KEY_PATH == "simple":
                    draft = await _speak_key(self.steps, gap, vis, dec, timing, i, events_of[i][0], pause)
                elif pause:
                    budget = KEY_PAUSE_COMBINED_WORDS if sum(e.key for e in events_of[i]) > 1 else PAUSE_MAX_WORDS
                    draft = await _write_pause(self.steps, gap, vis, dec, timing, i, budget)
                else:
                    draft = await _write_speak(self.steps, gap, vis, dec, timing, i)
            return dataclasses.replace(draft, key=key) if draft else None

        drafts = [d for d in await asyncio.gather(*(finish(i, it) for i, it in enumerate(items))) if d]
        return drafts, {it[0].start: it[3] for it in items}


def _sub_gap(parent: Gap, slot: Slot, shots: list) -> Gap:
    """`Gap` de un subhueco: el del padre si no se partió; si no, con el plano que más se solapa."""
    if abs(slot.start - parent.start) < 1e-6 and abs(slot.end - parent.end) < 1e-6:
        return parent
    idx = _main_shot(slot.start, slot.end, shots) if shots else parent.shot_index
    return dataclasses.replace(parent, start=round(slot.start, 3), end=round(slot.end, 3), shot=shots[idx],
                               shot_index=idx, prev_shot=shots[idx - 1] if idx > 0 else None)


def _enforce_coverage(dec: Decision, a: Assignment, gap: Gap, starts: list[float],
                      last_said: float | None) -> Decision:
    """(v4) CatDecide ordena pero no deja la pista vacía: si dice que no a un hueco (no pausa) y la densidad
    es baja con un evento de importancia >= 2, o se lleva COVERAGE_MAX_SILENCE_SECONDS sin AD con uno de
    importancia >= 1, se describe igualmente (con revisión)."""
    if dec.describe or a.slot.pause:
        return dec
    best = max(e.importance for e in a.events)
    low_density = density(starts, gap.start) < profile.target_per_min() and best >= max(2, profile.min_importance())
    silent = (last_said is not None and gap.start - last_said >= config.COVERAGE_MAX_SILENCE_SECONDS - 1e-6
              and best >= max(1, profile.min_importance()))
    if not (low_density or silent):
        return dec
    return dec.model_copy(update={"describe": True, "review": True, "importance": max(dec.importance, best)})


def gemini_decision(a: Assignment) -> Decision:
    """DECIDE_MODE="gemini": sin CatDecide; se describe con la importancia de Gemini (el modo lo fija el encaje)."""
    return Decision(describe=True, importance=max(e.importance for e in a.events), review=False, confidence=1.0,
                    tipo="accio", mode="duck")


def key_decision() -> Decision:
    """Un momento clave de la historia siempre se describe: no pasa por CatDecide."""
    return Decision(describe=True, importance=MAX_IMPORTANCE, review=False, confidence=1.0, tipo="escena",
                    mode="duck", key=True)


def _dialogue_window(gap: Gap) -> Window:
    return (gap.look_from if gap.look_from is not None else gap.start), gap.end


async def _differs(steps: Steps, place: str, new: str, timing: dict[str, float]) -> bool:
    """¿Lugar distinto? Sin CatDecide, cadenas distintas = lugar distinto; si CatDecide falla, el mismo."""
    if steps.places_differ is None:
        return True
    try:
        return await _call("decide", steps.places_differ, place, new, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.warning("places_differ falló (%s): se trata como el mismo lugar", exc)
        return False


async def _write_pause(steps: Steps, gap: Gap, vis: VisionResult, dec: Any, timing: dict[str, float],
                       i: int, budget: int = PAUSE_MAX_WORDS) -> _Draft | None:
    """Redacta (PAUSE_MAX_WORDS) y locuta una pausa pedida por el planificador."""
    try:
        text = await _checked_write(steps, vis, dec, budget, timing, f"pausa {i}")
        if not text.strip():
            return None
        audio = await _call("speak", steps.speak, text, None, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.error("write/speak falló en la pausa %d: se descarta: %s", i, exc)
        return None
    return _Draft(gap, vis, dec, text, audio, False, pause=True)


async def _speak_key(steps: Steps, gap: Gap, vis: VisionResult, dec: Decision, timing: dict[str, float], i: int,
                     event: Event, pause: bool) -> _Draft | None:
    """Camino simple: la frase del momento clave sale de `key_text` y se locuta (hueco: duck; pausa: sin límite)."""
    budget = PAUSE_MAX_WORDS if pause else budget_words(gap, "duck")
    try:
        text = await key_text(steps, event, budget, timing, _call)
        text = apply_fix(personalize(text, dec, vis.people, force=True) if text.strip() else text)
        if not text.strip():
            return None
        audio = await _call("speak", steps.speak, text, None if pause else gap.duration, timing=timing)
    except Exception as exc:  # noqa: BLE001
        log.error("key/speak ha fallat al moment clau %d: es descarta: %s", i, exc)
        return None
    return _Draft(gap, vis, dec, text, audio, pause or float(audio.duration) <= gap.duration + FIT_EPSILON,
                  pause=pause)
