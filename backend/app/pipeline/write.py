"""T12. Redacción de la audiodescripción en catalán con ALIA-40B.

    from backend.app.pipeline.write import budget_words, write
    sentence = write(vision, decision, budget_words(gap, decision.mode))

Una sola frase en estilo UNE 153020. Si supera el presupuesto de palabras se
pide acortar (hasta WRITE_MAX_SHORTEN_TRIES veces); el exceso residual lo absorbe T13 con la velocidad.
"""

from __future__ import annotations

import logging
import math
import re

from backend.app.clients import aina
from backend.app.config import (
    OPENING_MIN_SCENE_WORDS,
    OPENING_MIN_WORDS,
    PAUSE_MAX_WORDS,
    WORDS_PER_SECOND,
    WRITE_MAX_SHORTEN_TRIES,
    WRITE_MAX_TOKENS,
    WRITE_WORD_MARGIN,
)
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.vision import VisionResult

log = logging.getLogger("descriu.pipeline")

TEXT_KEYWORDS = ("text", "title", "titles", "words", "letters", "lettering",
                 "credits", "caption", "captions", "writing", "logo")
TEXT_MENTION = re.compile(r"\b(?:" + "|".join(TEXT_KEYWORDS) + r")\b", re.IGNORECASE)

QUOTE_CHARS = " \t\"'«»“”‘’"

SYSTEM_PROMPT = (
    "Ets un audiodescriptor professional que segueix la norma UNE 153020. "
    "Escrius audiodescripcions per a persones cegues. Normes: una sola frase "
    "en català, en present i en tercera persona; descriu només el que es veu, "
    "sense interpretar emocions ni intencions i sense anticipar el que passarà; "
    "no identifiquis ningú pel rostre (fes servir descripcions neutres, com "
    "«un home» o «una dona»). Fes servir NOMÉS fets presents a la descripció: no "
    "afegeixis objectes, causes, conseqüències ni detalls que no hi siguin; en "
    "cas de dubte, ometeix-ho. Respon només amb la frase, sense cometes ni "
    "explicacions."
)

CAST_RULE = (
    "Personatges ja presentats (etiquetes en català): {cast}. Si una persona de la descripció és "
    "una d'aquestes, usa EXACTAMENT la seva etiqueta; no diguis «un home» ni «una dona» si hi ha "
    "etiqueta. Si és una persona nova, fes servir una etiqueta curta pel seu aspecte "
    "(p. ex. «l'home de la camisa grisa»)."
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


def _people_lines(vision: VisionResult, decision: Decision) -> str:
    """Líneas de personajes (etiquetas conocidas y personas del fotograma) para el prompt."""
    lines = ""
    if vision.people:
        lines += f"Persones rellevants ara (anglès): {'; '.join(vision.people)}\n"
    if decision.cast:
        lines += CAST_RULE.format(cast="; ".join(f"«{c}»" for c in decision.cast)) + "\n"
    return lines


def _scene_line(vision: VisionResult, decision: Decision) -> str:
    """Escena nueva: la frase empieza por el lugar."""
    if not (decision.new_scene and vision.place):
        return ""
    return (f"L'escena canvia: comença la frase pel lloc nou (en anglès: {vision.place}), "
            "p. ex. «Al menjador, ...», dins del màxim de paraules.\n")


def build_prompt(vision: VisionResult, decision: Decision,
                 budget_words: int) -> list[dict]:
    """Mensajes para ALIA (el texto en pantalla literal no pasa por aquí)."""
    target = max(1, budget_words - WRITE_WORD_MARGIN)
    user = (
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision, decision)}{_scene_line(vision, decision)}"
        f"Escriu l'audiodescripció en català amb unes {target} paraules; "
        f"el màxim absolut és {budget_words} paraules. Usa només fets de la descripció."
    )
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def shorten(text: str, budget_words: int) -> str:
    """Pide una versión más corta: quita detalles secundarios, sin añadir nada."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Aquesta audiodescripció té {count_words(text)} paraules i el màxim "
            f"és exactament {budget_words}. Escurça-la: elimina els detalls "
            "secundaris (adjectius, llocs) i conserva subjecte i acció. No afegeixis "
            f"res nou. Respon només amb la frase.\n\n{text}"
        )},
    ]
    raw = aina.chat(messages, temperature=0.1, max_tokens=WRITE_MAX_TOKENS)
    return clean(raw)


SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def split_sentences(text: str) -> list[str]:
    return [x for x in SENTENCE_SPLIT.split(text.strip()) if x]


def first_sentences_within(text: str, budget_words: int) -> str | None:
    """Mayor prefijo de frases enteras que cabe en el presupuesto; None si no hay."""
    sentences = SENTENCE_SPLIT.split(text.strip())
    if len(sentences) < 2:
        return None
    for end in range(len(sentences) - 1, 0, -1):
        candidate = " ".join(sentences[:end])
        if count_words(candidate) <= budget_words:
            return candidate
    first = sentences[0]
    return first if count_words(first) <= budget_words else None


def _describes_text(description: str) -> bool:
    """La descripción menciona texto en pantalla (palabra completa)."""
    return TEXT_MENTION.search(description) is not None


def mentions_text_without_content(vision: VisionResult) -> bool:
    """La descripción habla de texto en pantalla pero no se pudo leer."""
    return not vision.on_screen_text.strip() and _describes_text(vision.description)


def _opening_prompt(vision: VisionResult, decision: Decision, budget_words: int,
                    strict: bool = False) -> list[dict]:
    target = max(1, budget_words - WRITE_WORD_MARGIN)
    user = (
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision, decision)}"
        "Situa l'espectador. La PRIMERA frase és només el lloc on som (i l'hora del dia si es veu), "
        "p. ex. \"Una aula d'institut.\"; després, en una segona frase obligatòria, qui hi ha i què fa. "
        f"Escriu l'audiodescripció en català amb unes {target} paraules; "
        f"el màxim absolut és {budget_words} paraules. Usa només fets de la descripció."
    )
    if strict:
        user += (f" IMPORTANT: la resposta ha de tenir DUES frases i almenys {OPENING_MIN_WORDS} "
                 "paraules: primer el lloc, després qui hi ha.")
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def _opening_scene(vision: VisionResult, decision: Decision, budget_words: int,
                   strict: bool = False) -> str:
    """Una llamada a ALIA y recorte al presupuesto."""
    scene = clean(aina.chat(_opening_prompt(vision, decision, budget_words, strict),
                            temperature=0.1, max_tokens=WRITE_MAX_TOKENS))
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(scene) <= budget_words:
            break
        scene = shorten(scene, budget_words)
    return scene


def _opening_ok(scene: str) -> bool:
    return count_words(scene) >= OPENING_MIN_WORDS and len(split_sentences(scene)) >= 2


def _opening_from_vision(place: str, vision: VisionResult, budget_words: int) -> str:
    """Último recurso: lugar + primera frase de la descripción visual traducida, sin añadir nada."""
    sentences = split_sentences(vision.description)
    first = sentences[0] if sentences else ""
    who = clean(aina.chat(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": f"Tradueix al català, fidelment i sense afegir res: {first}"}],
        temperature=0.0, max_tokens=WRITE_MAX_TOKENS)) if first else ""
    room = max(1, budget_words - count_words(place))
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(who) <= room:
            break
        who = shorten(who, room)
    return f"{place} {who}".strip() if who else place


def _write_opening(vision: VisionResult, decision: Decision, budget_words: int) -> str:
    """Apertura: lugar + personas (+ texto en pantalla literal si cabe; si no, solo el texto)."""
    literal = ""
    if vision.on_screen_text.strip():
        literal = clean("Apareix el text: " + " ".join(vision.on_screen_text.split()))
        budget_words -= count_words(literal)
        if budget_words < OPENING_MIN_SCENE_WORDS:
            return literal
    scene = _opening_scene(vision, decision, budget_words)
    if not _opening_ok(scene):
        log.info("write: apertura curta (%r); es reintenta amb un prompt més estricte", scene)
        scene = _opening_scene(vision, decision, budget_words, strict=True)
    if not _opening_ok(scene):
        sentences = split_sentences(scene)
        place = sentences[0] if sentences else scene
        scene = _opening_from_vision(place, vision, budget_words)
    return f"{scene} {literal}".strip()


def write(vision: VisionResult, decision: Decision, budget_words: int) -> str:
    """Redacta la frase en catalán; acorta con reintentos y, si no basta, recorta por frases."""
    if decision.opening:
        return _write_opening(vision, decision, budget_words)
    if vision.on_screen_text.strip() and (
            decision.tipo == "text" or _describes_text(vision.description)):
        normalized = " ".join(vision.on_screen_text.split())
        return clean(f"Apareix el text: {normalized}")
    if mentions_text_without_content(vision):
        log.info("write: la descripción menciona texto sin contenido legible; se omite")
        return ""
    raw = aina.chat(build_prompt(vision, decision, budget_words),
                    temperature=0.1, max_tokens=WRITE_MAX_TOKENS)
    text = clean(raw)
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(text) <= budget_words:
            return text
        text = shorten(text, budget_words)
    if count_words(text) > budget_words:
        text = first_sentences_within(text, budget_words) or text
    return text
