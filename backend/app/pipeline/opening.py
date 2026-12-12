"""Descripción inicial: el espectador siempre oye dónde está en t=0.

`add_opening` marca (o inserta) un hueco de apertura en t=0. Si el primer hueco
real empieza antes de OPENING_MERGE_SECONDS se convierte en la apertura; si no,
se inserta uno mínimo sobre el primer plano.
"""

from __future__ import annotations

import dataclasses
import re

from ..config import OPENING_CROWD, OPENING_MAX_WORDS, OPENING_MERGE_SECONDS, OPENING_SPAN_SECONDS
from .decide import MAX_IMPORTANCE, Decision
from .gaps import Gap
from .ingest import Shot
from .vision import VisionResult


def add_opening(gaps: list[Gap], ing) -> list[Gap]:
    """Los huecos con una apertura en t=0 (marcada con `opening=True`)."""
    first_shot = ing.shots[0] if ing.shots else Shot(0.0, ing.duration)
    if gaps and gaps[0].start < OPENING_MERGE_SECONDS:
        return [dataclasses.replace(gaps[0], start=0.0, shot=first_shot, prev_shot=None,
                                    shot_index=0, opening=True), *gaps[1:]]
    span = min(OPENING_SPAN_SECONDS, ing.duration)
    return [Gap(0.0, span, first_shot, None, 0, opening=True), *gaps]


COUNT_MASCULINE = ("", "un", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou", "deu")
COUNT_FEMININE = ("", "una", "dues", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou", "deu")
MASCULINE = re.compile(r"\b(?:home|noi|nen)\b", re.I)
FEMININE = re.compile(r"\b(?:dona|noia|nena)\b", re.I)


def _sentence(text: str) -> str:
    text = " ".join(text.split()).rstrip(".!?… ")
    return text[:1].upper() + text[1:] + "." if text else ""


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " i " + items[-1] if items else ""


def _people_sentence(setting, with_labels: bool = True) -> str:
    """«Dos homes: l'home alt amb jersei blau i l'home baix amb camisa grisa.» (nombre en palabras + etiquetas)."""
    n = max(setting.people_count, len(setting.people))
    if n == 0:
        return ""
    labels = list(setting.people)
    if n == 1 and len(labels) == 1:
        return _sentence(labels[0])  # una sola persona: basta su etiqueta
    if n > OPENING_CROWD:
        head = "Molta gent"
    else:
        masculine = bool(labels) and len(labels) == n and all(MASCULINE.search(x) for x in labels)
        feminine = bool(labels) and len(labels) == n and all(FEMININE.search(x) for x in labels)
        noun = "homes" if masculine else "dones" if feminine else "persones"
        if n == 1:
            noun = noun[:-1] if noun != "persones" else "persona"
        word = (COUNT_FEMININE if noun in ("dones", "persones", "persona", "dona") else COUNT_MASCULINE)[n]
        head = f"{word} {noun}"
    if not (labels and with_labels):
        return _sentence(head)
    return _sentence(f"{head}: {_join(labels)}" if len(labels) == n else f"{head}, entre elles {_join(labels)}")


def _place_sentence(setting) -> str:
    return _sentence(", ".join(x for x in (setting.place, setting.time_of_day) if x))


def _words(text: str) -> int:
    return len(text.split())


def build_opening_draft(setting, max_words: int = OPENING_MAX_WORDS) -> str:
    """Apertura determinista en catalán: «<Lugar>. <N personas + etiquetas>. <elementos>.» dentro de `max_words`.

    Si no cabe se recorta primero la lista de elementos, luego las etiquetas y, por último, el lugar manda.
    """
    place = _place_sentence(setting)
    elements = list(setting.elements)
    for with_labels in (True, False):
        people = _people_sentence(setting, with_labels)
        for k in range(len(elements), -1, -1):
            text = " ".join(x for x in (place, people, _sentence(_join(elements[:k]))) if x)
            if _words(text) <= max_words:
                return text
    return place


def with_setting(vis: VisionResult, story) -> VisionResult:
    """Visión de la apertura enriquecida con la ambientación de la historia: el texto que ve el redactor (quién,
    dónde, cuándo y los elementos que importan) y la apertura determinista en catalán (`opening_draft`).
    Sin historia, la visión no cambia."""
    setting = story.setting if story is not None else None
    if setting is None or not (setting.place or setting.people or setting.elements or setting.opening_ca):
        return vis
    where = ", ".join(x for x in (setting.place, setting.time_of_day) if x)
    parts = [f"Setting: {where}." if where else "",
             f"People present ({max(setting.people_count, len(setting.people))}): {'; '.join(setting.people)}."
             if setting.people else "",
             f"Visible at the start: {'; '.join(setting.elements)}." if setting.elements else ""]
    context = " ".join(p for p in parts if p)
    return vis.model_copy(update={"description": f"{context} {vis.description}".strip(),
                                  "place": setting.place or vis.place,
                                  "people": list(setting.people) or vis.people,
                                  "opening_draft": build_opening_draft(setting),
                                  "opening_ca": setting.opening_ca})


def opening_decision() -> Decision:
    """La apertura siempre se describe: no pasa por CatDecide."""
    return Decision(describe=True, importance=MAX_IMPORTANCE, review=False, confidence=1.0,
                    tipo="escena", mode="duck", opening=True)
