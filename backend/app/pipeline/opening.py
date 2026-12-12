"""Descripción inicial: el espectador siempre oye dónde está en t=0.

`add_opening` marca (o inserta) un hueco de apertura en t=0. Si el primer hueco
real empieza antes de OPENING_MERGE_SECONDS se convierte en la apertura; si no,
se inserta uno mínimo sobre el primer plano.
"""

from __future__ import annotations

import dataclasses

from ..config import OPENING_MERGE_SECONDS, OPENING_SPAN_SECONDS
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


def with_setting(vis: VisionResult, story) -> VisionResult:
    """Visión de la apertura enriquecida con la ambientación de la historia (quién, dónde, cuándo y los
    elementos que importan para la historia, sin avanzar nada). Sin historia, la visión no cambia."""
    setting = story.setting if story is not None else None
    if setting is None or not (setting.place or setting.people or setting.at_start):
        return vis
    where = ", ".join(x for x in (setting.place, setting.time) if x)
    parts = [f"Setting: {where}." if where else "",
             f"People present: {'; '.join(setting.people)}." if setting.people else "",
             f"Visible at the start: {setting.at_start}" if setting.at_start else ""]
    context = " ".join(p for p in parts if p)
    return vis.model_copy(update={"description": f"{context} {vis.description}".strip(),
                                  "place": setting.place or vis.place,
                                  "people": list(setting.people) or vis.people})


def opening_decision() -> Decision:
    """La apertura siempre se describe: no pasa por CatDecide."""
    return Decision(describe=True, importance=MAX_IMPORTANCE, review=False, confidence=1.0,
                    tipo="escena", mode="duck", opening=True)
