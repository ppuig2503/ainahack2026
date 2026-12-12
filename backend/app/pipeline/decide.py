"""T11. Decisión con CatDecide-1: ¿se describe este hueco y cómo?

    from backend.app.pipeline.decide import decide, PrevDescription
    d = decide(gap, vision, context="diàleg proper", prev=PrevDescription(text="...", end=12.0))
    d.describe, d.mode, d.review

CatDecide responde cuatro preguntas sobre el `estat` (JSON); `apply_rules` las
convierte en una Decision sin red, de modo que las reglas se prueban aparte.

Reglas: la certeza de `aporta` solo marca revisión; una descripción normal con
confianza menor que SAY_MIN_CONFIDENCE no se dice (la clave y la apertura sí); la pausa exige `pausa` cierta con su propio umbral de
confianza (DECIDE_PAUSE_MIN_CONFIDENCE) e importancia máxima.
"""

from __future__ import annotations

import json
import logging
from typing import Literal

from pydantic import BaseModel

from backend.app import config
from backend.app.clients import aina
from backend.app.clients.aina import DecideAnswer, DecideQuestion
from backend.app.config import (
    DECIDE_LONG_GAP_SECONDS,
    DECIDE_MIN_CONFIDENCE,
    DECIDE_PAUSE_MIN_CONFIDENCE,
    DECIDE_SHORT_GAP_SECONDS,
    SAY_MIN_CONFIDENCE,
)
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.vision import VisionResult

log = logging.getLogger("descriu.pipeline")

# Importancia a partir de la cual se describe siempre (0-3).
HIGH_IMPORTANCE = 2
MAX_IMPORTANCE = 3


class PrevDescription(BaseModel):
    text: str
    end: float


class Decision(BaseModel):
    describe: bool
    review: bool
    mode: Literal["duck", "pause"]
    confidence: float
    importance: int
    tipo: str
    opening: bool = False  # la descripción inicial se redacta con otro prompt
    new_scene: bool = False  # cambio de lugar: la frase empieza por el lugar
    cast: list[str] = []  # etiquetas de personajes ya presentados (memoria del vídeo)
    dialogue: str = ""  # diálogo de la ventana del hueco (para no repetirlo)
    names: dict[str, str] = {}  # etiqueta -> nombre activo (solo con evidencia suficiente)
    new_names: list[str] = []  # nombres que se presentan ahora (llevan también el aspecto)
    name_genders: dict[str, str] = {}  # nombre -> "m"/"f" (de la pasada de historia)
    key: bool = False  # momento clave de la historia: si el fact check falla se reintenta sin etiquetas


QUESTIONS: dict[str, DecideQuestion] = {
    "aporta": {
        "type": "noul",
        "instructions": (
            "Segons l'estat, la descripció aporta informació visual que el diàleg "
            "no diu ja i que no és a la descripció anterior?"
        ),
    },
    "importancia": {
        "type": "score",
        "instructions": (
            "Segons l'estat, quant necessita aquesta informació una persona "
            "que no veu el vídeo?"
        ),
        "criteria": [
            "Prescindible",
            "Ambiental",
            "Ajuda a seguir-lo",
            "Imprescindible per entendre'l",
        ],
    },
    "tipo": {
        "type": "choice",
        "instructions": "Segons l'estat, de quin tipus és el que cal descriure?",
        "criteria": {
            "accio": "Acció: algú fa alguna cosa o passa un esdeveniment",
            "lloc": "Canvi de lloc: l'escena es trasllada a un altre espai o moment",
            "text": "Text en pantalla: apareix un rètol, títol o subtítol que cal llegir",
            "persona": "Persona que apareix: entra o es mostra un personatge nou",
            "res": "Res rellevant: cap dels casos anteriors",
        },
    },
    "pausa": {
        "type": "noul",
        "instructions": (
            "Segons l'estat, és tan important que mereix aturar el vídeo "
            "per poder-ho descriure?"
        ),
    },
}


def build_state(gap: Gap, vision: VisionResult, context: str,
                prev: PrevDescription | None) -> str:
    return json.dumps(
        {
            "descripcio": vision.description,
            "text_en_pantalla": vision.on_screen_text,
            "dialeg": context,
            "durada_hueco": gap.duration,
            "descripcio_anterior": prev.text if prev else "",
        },
        ensure_ascii=False,
    )


def _is_sure(answer: DecideAnswer) -> bool:
    """CatDecide marca decided=False incluso con confianza alta: usamos la nuestra."""
    return answer["decided"] or answer["confidence"] >= DECIDE_MIN_CONFIDENCE


def _is_true(answer: DecideAnswer) -> bool:
    return _is_sure(answer) and answer["choice"] == "true"


def _wants_pause(answer: DecideAnswer) -> bool:
    """La confianza de pausa ronda 0.6-0.7: umbral propio, más bajo."""
    if answer["choice"] != "true":
        return False
    return answer["decided"] or answer["confidence"] >= DECIDE_PAUSE_MIN_CONFIDENCE


def _low_importance_fits(gap: Gap, prev: PrevDescription | None) -> bool:
    """Una descripción poco importante solo cabe en un hueco largo y sin otra cerca."""
    if gap.duration < DECIDE_SHORT_GAP_SECONDS:
        return False
    return prev is None or gap.start - prev.end >= DECIDE_LONG_GAP_SECONDS


def _should_describe(aporta: DecideAnswer, importance: int,
                     gap: Gap, prev: PrevDescription | None) -> bool:
    if not _is_true(aporta):
        return False
    if importance >= HIGH_IMPORTANCE:
        return True
    return _low_importance_fits(gap, prev)


def apply_rules(answers: dict[str, DecideAnswer], gap: Gap,
                prev: PrevDescription | None, description: str = "") -> Decision:
    missing = [key for key in QUESTIONS if key not in answers]
    if missing:
        raise KeyError(f"CatDecide no ha respost: {', '.join(missing)}")
    importance = int(answers["importancia"]["choice"])
    review = not _is_sure(answers["aporta"])
    confidence = answers["aporta"]["confidence"]
    if config.DECIDE_MODE == "cat":  # solo CatDecide: «aporta» con su confianza, sin la regla de importancia
        describe = answers["aporta"]["choice"] == "true" and (
            answers["aporta"]["decided"] or confidence >= config.CAT_MIN_CONFIDENCE)
        if not describe:
            log.info("cat: descartada (%s, confiança %.2f) a %.2f-%.2f s: %s", answers["aporta"]["choice"],
                     confidence, gap.start, gap.end, description)
    else:
        describe = _should_describe(answers["aporta"], importance, gap, prev)
    if describe and config.DECIDE_MODE != "cat" and confidence < SAY_MIN_CONFIDENCE:
        log.info("descripció descartada per confiança %.2f < %.2f a %.2f-%.2f s: %s",
                 confidence, SAY_MIN_CONFIDENCE, gap.start, gap.end, description)
        describe = False
    pause = _wants_pause(answers["pausa"]) and importance == MAX_IMPORTANCE
    return Decision(
        describe=describe,
        review=review,
        mode="pause" if pause else "duck",
        confidence=confidence,
        importance=importance,
        tipo=answers["tipo"]["choice"],
    )


def decide(gap: Gap, vision: VisionResult, context: str = "",
           prev: PrevDescription | None = None) -> Decision:
    state = build_state(gap, vision, context, prev)
    answers = aina.decide(state, QUESTIONS)
    return apply_rules(answers, gap, prev, vision.description)
