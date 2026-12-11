"""T12. Redacción de la audiodescripción en catalán con ALIA-40B.

    from backend.app.pipeline.write import budget_words, write
    sentence = write(vision, decision, budget_words(gap, decision.mode))

Una sola frase en estilo UNE 153020. Si supera el presupuesto de palabras se
pide un único acortado; el exceso residual lo absorbe T13 con la velocidad.
"""

from __future__ import annotations

import math

from backend.app.clients import aina
from backend.app.config import PAUSE_MAX_WORDS, WORDS_PER_SECOND, WRITE_MAX_TOKENS
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.vision import VisionResult

QUOTE_CHARS = " \t\"'«»“”‘’"

SYSTEM_PROMPT = (
    "Ets un audiodescriptor professional que segueix la norma UNE 153020. "
    "Escrius audiodescripcions per a persones cegues. Normes: una sola frase "
    "en català, en present i en tercera persona; descriu només el que es veu, "
    "sense interpretar emocions ni intencions i sense anticipar el que passarà; "
    "no identifiquis ningú pel rostre (fes servir descripcions neutres, com "
    "«un home» o «una dona»). Respon només amb la frase, sense cometes ni "
    "explicacions."
)


def budget_words(gap: Gap, mode: str) -> int:
    """Palabras que caben: fijo en pausa; en duck, las que se dicen en el hueco."""
    if mode == "pause":
        return PAUSE_MAX_WORDS
    return max(1, math.floor(WORDS_PER_SECOND * gap.duration))


def count_words(text: str) -> int:
    return len(text.split())


def clean(text: str) -> str:
    """Primera línea no vacía, sin comillas ni espacios de más y acabada en punto."""
    lines = (line.strip(QUOTE_CHARS) for line in text.splitlines())
    first = next((line for line in lines if line), "")
    if first and first[-1] not in ".!?…":
        first += "."
    return first


def build_prompt(vision: VisionResult, decision: Decision,
                 budget_words: int) -> list[dict]:
    """Mensajes para ALIA; si toca leer texto en pantalla, debe ir literal."""
    user = (
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"Escriu l'audiodescripció en català amb un màxim de {budget_words} paraules."
    )
    if decision.tipo == "text" and vision.on_screen_text:
        user += (
            "\nLa frase ha de llegir literalment el text que apareix en pantalla "
            "(per exemple: «Apareix el text: ...»), sense traduir-lo ni "
            f"modificar-lo: {vision.on_screen_text}"
        )
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def shorten(text: str, budget_words: int) -> str:
    """Pide una versión más corta con el mismo sentido (una sola vez)."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Escurça aquesta audiodescripció mantenint el sentit, amb un màxim de "
            f"{budget_words} paraules. Respon només amb la frase.\n\n{text}"
        )},
    ]
    raw = aina.chat(messages, temperature=0.1, max_tokens=WRITE_MAX_TOKENS)
    return clean(raw)


def write(vision: VisionResult, decision: Decision, budget_words: int) -> str:
    """Redacta la frase en catalán y la acorta una vez si pasa del presupuesto."""
    raw = aina.chat(build_prompt(vision, decision, budget_words),
                    temperature=0.1, max_tokens=WRITE_MAX_TOKENS)
    text = clean(raw)
    if count_words(text) > budget_words:
        text = shorten(text, budget_words)
    return text
