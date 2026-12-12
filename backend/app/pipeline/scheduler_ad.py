"""Lista 2 y planificador del motor de dos listas (puro, sin red).

Lista 1: eventos visuales (`events.Event`). Lista 2: huecos (silencios) y, si hace falta, pausas.
`schedule` rellena cada hueco, en orden, con el evento no dicho más importante:

- candidatos: t <= fin del hueco, t >= inicio - EVENT_MAX_AGE y no anteriores al último cambio de
  escena ya anunciado; importancia 0 nunca; importancia 1 solo en huecos >= EVENT_LOW_SLOT_SECONDS;
- gana la mayor importancia y, a igualdad, el más reciente; si el presupuesto de palabras lo permite
  y ambos son de importancia >= EVENT_COMBINE_MIN_IMPORTANCE, se une un segundo evento en la frase;
- un evento de importancia 3 que no ha cabido en ningún hueco antes de caducar pide una pausa al
  final del siguiente tramo de voz (respetando el intervalo mínimo entre pausas);
- los momentos clave (`Event.key`, de la pasada de historia) ganan a cualquier evento de ventana, no se
  descartan por un cambio de escena y no se unen con ningún otro evento (cada uno va solo en su hueco o pausa); si caducan sin hueco piden pausa
  en el primer corte de frase (silencio >= KEY_BREAK_MIN_SILENCE) a <= KEY_PAUSE_SEARCH_SECONDS de t o, si no
  hay, justo en t, con presupuesto propio (una pausa clave cada PAUSE_KEY_INTERVAL_SECONDS; dos que chocan se unen);
- los eventos que sobran caducan; los que aún pueden decirse en el trozo siguiente pasan a `pending`.

No se llama a CatDecide aquí: el planificador solo propone; la decisión y el modo por encaje
(duck/pausa/descartar) siguen en el orquestador.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..config import (EVENT_COMBINE_MIN_IMPORTANCE, EVENT_COMBINE_MIN_WORDS, EVENT_LOW_SLOT_SECONDS,
                      EVENT_MAX_AGE, EVENT_PENDING_MAX, KEY_BREAK_MIN_SILENCE, KEY_MAX_AGE_SECONDS,
                      KEY_MIN_SLOT_SECONDS,
                      KEY_PAUSE_SEARCH_SECONDS, PAUSE_KEY_INTERVAL_SECONDS, PAUSE_MAX_WORDS,
                      PAUSE_MIN_INTERVAL_SECONDS, WORDS_PER_SECOND)
from .. import config
from .events import MAX_IMPORTANCE, Event

EPS = 1e-6
PAUSE_CLASH_SECONDS = 0.05  # una pausa no puede empezar donde ya empieza otro segmento


@dataclass(frozen=True)
class Slot:
    start: float
    end: float
    pause: bool = False  # pausa pedida por un evento esencial (el vídeo se para en `start`)

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Assignment:
    slot: Slot
    events: tuple[Event, ...]  # en orden cronológico; uno o dos


@dataclass(frozen=True)
class Plan:
    assignments: list[Assignment]
    pending: list[Event]  # sin decir y aún vigentes al final del tramo (para el trozo siguiente)


def slot_words(slot: Slot) -> int:
    """Palabras que caben en el hueco (en una pausa, el presupuesto fijo de pausa)."""
    if slot.pause:
        return PAUSE_MAX_WORDS
    return max(1, math.floor(WORDS_PER_SECOND * slot.duration))


def _eligible(e: Event, slot: Slot, cutoff: float) -> bool:
    if e.importance <= 0 or (e.t < cutoff - EPS and not e.key):
        return False
    if e.key and slot.duration < KEY_MIN_SLOT_SECONDS - EPS:
        return False  # su frase no cabría: pausa en un corte de frase
    max_age = KEY_MAX_AGE_SECONDS if e.key else EVENT_MAX_AGE
    if e.t > slot.end + EPS or e.t < slot.start - max_age - EPS:
        return False
    return e.importance >= 2 or slot.duration >= EVENT_LOW_SLOT_SECONDS - EPS


def _best(events: list[Event]) -> Event | None:
    return max(events, key=lambda e: (e.key, e.importance, e.t), default=None)


def pick_events(candidates: list[Event], slot: Slot) -> tuple[Event, ...]:
    """Evento ganador del hueco y, si procede, un segundo para la misma frase."""
    first = _best(candidates)
    if first is None:
        return ()
    if first.key or config.KEY_PATH == "simple":  # simple: nada se une, cada evento va solo
        return (first,)  # un momento clave va solo: la frase dice exactamente lo que importa
    rest = [e for e in candidates if e is not first and e.importance >= EVENT_COMBINE_MIN_IMPORTANCE]
    second = _best(rest)
    if (second is None or first.importance < EVENT_COMBINE_MIN_IMPORTANCE
            or slot_words(slot) < EVENT_COMBINE_MIN_WORDS):
        return (first,)
    return tuple(sorted((first, second), key=lambda e: e.t))


def _scene_cut(events: list[Event], t: float, cutoff: float) -> float:
    """Último cambio de escena en o antes de `t`: lo anterior es de la escena que ya se dejó atrás."""
    return max([cutoff, *(e.t for e in events if e.scene_start and e.t <= t + EPS)])


def _fill_slots(events: list[Event], slots: list[Slot]) -> tuple[list[Assignment], set[Event], float]:
    """Primera pasada: cada hueco, en orden, toma sus candidatos. Devuelve también el corte de escena."""
    said: set[Event] = set()
    cutoff = float("-inf")
    out: list[Assignment] = []
    for slot in sorted(slots, key=lambda s: s.start):
        cands = [e for e in events if e not in said and _eligible(e, slot, cutoff)]
        if not cands:
            continue
        cutoff = _scene_cut(events, _best(cands).t, cutoff)  # el ganador anuncia su escena
        chosen = pick_events([e for e in cands if e.t >= cutoff - EPS or e.key], slot)
        said.update(chosen)
        out.append(Assignment(slot, chosen))
    return out, said, cutoff


def pause_point(speech: list[tuple[float, float]], t: float) -> float | None:
    """Final del tramo de voz que contiene `t` o, si no hay, del siguiente (None si no hay más voz)."""
    ends = [end for start, end in sorted(speech) if end >= t - EPS]
    return ends[0] if ends else None


def _pause_ok(at: float, interval: float, last_pause_end: float | None, chosen: list[float]) -> bool:
    """¿Hay `interval` s de distancia a la última pausa anterior y a las ya elegidas aquí?"""
    if last_pause_end is not None and at - last_pause_end < interval - EPS:
        return False
    return all(abs(at - c) >= interval - EPS for c in chosen)


def break_points(speech: list[tuple[float, float]], min_silence: float = KEY_BREAK_MIN_SILENCE) -> list[float]:
    """Finales de tramo de voz seguidos de un silencio >= `min_silence` (cortes de frase) y el último final."""
    regions = sorted(speech)
    return [end for (_, end), nxt in zip(regions, [*regions[1:], None])
            if nxt is None or nxt[0] - end >= min_silence - EPS]


def key_pause_point(speech: list[tuple[float, float]], t: float) -> float:
    """Primer corte de frase en [t, t + KEY_PAUSE_SEARCH_SECONDS]; si no hay, el propio `t`."""
    return next((b for b in break_points(speech) if t - EPS <= b <= t + KEY_PAUSE_SEARCH_SECONDS), t)


def _separate_key_pauses(keys: list[Event], speech: list[tuple[float, float]], last_pause_end: float | None,
                         taken: list[float]) -> list[Assignment]:
    """Camino simple: una pausa por momento clave, sin unirlos. Si dos chocan (menos de PAUSE_KEY_INTERVAL_SECONDS)
    se queda el de mayor importancia (a igualdad, el primero) y el otro se descarta."""
    chosen: list[tuple[float, Event]] = []
    for e in sorted(keys, key=lambda x: x.t):
        at = key_pause_point(speech, e.t)
        if last_pause_end is not None and at - last_pause_end < PAUSE_KEY_INTERVAL_SECONDS - EPS:
            continue
        if chosen and at - chosen[-1][0] < PAUSE_KEY_INTERVAL_SECONDS - EPS:
            if e.importance <= chosen[-1][1].importance:
                continue
            chosen.pop()
        chosen.append((at, e))
    out: list[Assignment] = []
    for at, e in chosen:
        while any(abs(at - start) < PAUSE_CLASH_SECONDS for start in taken):
            at = round(at + 2 * PAUSE_CLASH_SECONDS, 3)  # ahí ya habla otro hueco
        out.append(Assignment(Slot(at, at, pause=True), (e,)))
    return out


def _key_pauses(keys: list[Event], speech: list[tuple[float, float]], last_pause_end: float | None,
                taken: list[float]) -> list[Assignment]:
    """Una pausa por momento clave sin hueco, con presupuesto propio (una cada PAUSE_KEY_INTERVAL_SECONDS).

    Si dos chocan, se unen en una sola pausa (la del segundo, cuando ya se ven los dos resultados).
    """
    if config.KEY_PATH == "simple":
        return _separate_key_pauses(keys, speech, last_pause_end, taken)
    groups: list[tuple[float, list[Event]]] = []
    for e in sorted(keys, key=lambda x: x.t):
        at = key_pause_point(speech, e.t)
        if groups and at - groups[-1][0] < PAUSE_KEY_INTERVAL_SECONDS - EPS:
            groups[-1] = (max(at, groups[-1][0]), [*groups[-1][1], e])
        else:
            groups.append((at, [e]))
    out: list[Assignment] = []
    for at, events in groups:
        if last_pause_end is not None and at - last_pause_end < PAUSE_KEY_INTERVAL_SECONDS - EPS:
            continue
        while any(abs(at - start) < PAUSE_CLASH_SECONDS for start in taken):
            at = round(at + 2 * PAUSE_CLASH_SECONDS, 3)  # ahí ya habla otro hueco
        out.append(Assignment(Slot(at, at, pause=True), tuple(events[-2:])))
    return out


def _force_pauses(urgent: list[Event], speech: list[tuple[float, float]], last_pause_end: float | None,
                  taken: list[float]) -> list[Assignment]:
    """Pausas de los eventos esenciales sin hueco. Los momentos clave van primero, con presupuesto propio
    (`_key_pauses`); los normales piden el final del tramo de voz y PAUSE_MIN_INTERVAL_SECONDS."""
    pauses = _key_pauses([e for e in urgent if e.key], speech, last_pause_end, taken)
    chosen = [a.slot.start for a in pauses]
    for e in sorted((e for e in urgent if not e.key), key=lambda x: x.t):
        at = pause_point(speech, e.t)
        if at is None or at - e.t > EVENT_MAX_AGE:
            continue
        if any(abs(at - start) < PAUSE_CLASH_SECONDS for start in [*taken, *chosen]):
            continue  # ahí ya habla otro hueco: dos segmentos no pueden empezar a la vez
        if not _pause_ok(at, PAUSE_MIN_INTERVAL_SECONDS, last_pause_end, chosen):
            continue
        pauses.append(Assignment(Slot(at, at, pause=True), (e,)))
        chosen.append(at)
    return pauses


def schedule(events: list[Event], slots: list[Slot], speech: list[tuple[float, float]] | None = None, *,
             last_pause_end: float | None = None, span_end: float | None = None, carry: bool = False) -> Plan:
    """Asignaciones (hueco o pausa -> eventos) y eventos pendientes.

    Con `carry` (streaming) los eventos sin decir que seguirían vigentes tras `span_end` no fuerzan
    pausa ni caducan: pasan a `pending` para el trozo siguiente (como mucho EVENT_PENDING_MAX).
    """
    ordered = sorted(events, key=lambda e: e.t)
    assignments, said, cutoff = _fill_slots(ordered, slots)
    live = [e for e in ordered if e not in said and (e.t >= cutoff - EPS or e.key) and e.importance > 0]
    carried = [e for e in live if carry and span_end is not None and e.t + EVENT_MAX_AGE > span_end]
    urgent = [e for e in live if e.importance == MAX_IMPORTANCE and e not in carried]
    pauses = _force_pauses(urgent, speech or [], last_pause_end, [a.slot.start for a in assignments])
    top = sorted(carried, key=lambda e: (e.key, e.importance, e.t), reverse=True)[:EVENT_PENDING_MAX]
    return Plan(sorted([*assignments, *pauses], key=lambda a: a.slot.start), sorted(top, key=lambda e: e.t))
