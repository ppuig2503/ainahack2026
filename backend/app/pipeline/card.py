"""Ficha de contexto activa durante un `process_gaps` (ContextVar: cada tarea e hilo hereda la suya)."""

from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("descriu.context")


@dataclass(frozen=True)
class Card:
    """Lo que la ficha aporta a los pasos: pista para Gemini, nombres para ALIA y corrector de texto."""

    hint: str = ""
    names: tuple[str, ...] = ()
    fix: Callable[[str], str] | None = None
    digest: str = ""
    people: str = ""  # reparto del vídeo para Gemini (memory.people_hint); no entra en `digest`


ACTIVE: ContextVar[Card] = ContextVar("descriu_card", default=Card())


def apply_fix(text: str) -> str:
    """Corrige nombres/artículos con la ficha activa; si falla, deja el texto tal cual."""
    fix = ACTIVE.get().fix
    if fix is None or not text:
        return text
    try:
        return fix(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("fix_names falló: %s; se deja el texto sin cambiar", exc)
        return text
