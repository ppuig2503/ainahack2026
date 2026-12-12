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
    OPENING_DUPLICATE_OVERLAP,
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
    "(p. ex. «l'home de la camisa grisa»). Exemple: amb l'etiqueta «l'home de la camisa grisa», "
    "escriu «L'home de la camisa grisa obre la porta.», no «Un home obre la porta.»."
)

GENERIC_PEOPLE = (
    (re.compile(r"\b(?:home|noi|nen)\b", re.IGNORECASE),
     re.compile(r"\b(?:un|el)\s+(?:home|noi|nen)\b(?!\s+(?:amb|de|d'|vestit|que)\b)", re.IGNORECASE)),
    (re.compile(r"\b(?:dona|noia|nena)\b", re.IGNORECASE),
     re.compile(r"\b(?:una|la)\s+(?:dona|noia|nena)\b(?!\s+(?:amb|de|d'|vestida|que)\b)", re.IGNORECASE)),
)


def _capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _sub_generic(text: str, generic: re.Pattern, label: str) -> str:
    """Sustituye la frase genérica por la etiqueta (con mayúscula al empezar frase)."""
    def repl(m: re.Match) -> str:
        before = text[:m.start()].rstrip()
        return _capitalize_first(label) if not before or before[-1] in ".!?…" else label
    return generic.sub(repl, text)


def apply_cast_labels(text: str, cast: list[str]) -> str:
    """Cambia «un home»/«una dona»… por la etiqueta del reparto, solo si es inequívoca
    (exactamente una etiqueta del mismo género en el reparto)."""
    for noun, generic in GENERIC_PEOPLE:
        labels = [c for c in cast if noun.search(c)]
        if len(labels) == 1:
            text = _sub_generic(text, generic, labels[0])
    return text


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


def _cast_line(decision: Decision) -> str:
    if not decision.cast:
        return ""
    return CAST_RULE.format(cast="; ".join(f"«{c}»" for c in decision.cast)) + "\n"


def _people_lines(vision: VisionResult) -> str:
    if not vision.people:
        return ""
    return f"Persones rellevants ara (anglès): {'; '.join(vision.people)}\n"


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
        f"{_cast_line(decision)}"
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision)}{_scene_line(vision, decision)}"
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
        f"{_cast_line(decision)}"
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision)}"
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


def _translate_place(place: str) -> str:
    """Lugar de la visión (inglés) como frase corta en catalán: «Una aula d'institut.»; vacío si no hay."""
    if not place.strip():
        return ""
    raw = aina.chat(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": (
             f"Tradueix al català aquest lloc com una frase nominal curta acabada en punt, "
             f"p. ex. «Una aula d'institut.»: {place}")}],
        temperature=0.0, max_tokens=WRITE_MAX_TOKENS)
    return clean(raw)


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


def dedupe_sentences(text: str) -> str:
    """Quita frases casi idénticas (misma bolsa de palabras >= 70 % solapada)."""
    kept: list[tuple[str, set[str]]] = []
    for sentence in split_sentences(text):
        words = set(re.findall(r"\w+", sentence.casefold()))
        if any(words and len(words & w) / max(len(words), len(w)) >= OPENING_DUPLICATE_OVERLAP
               for _, w in kept):
            continue
        kept.append((sentence, words))
    return " ".join(s for s, _ in kept)


def fit_opening(scene: str, cast: list[str], budget_words: int) -> str:
    """Apertura dentro del presupuesto: sin repetidas, recorte por frases y, si no cabe, lugar + personaje."""
    scene = dedupe_sentences(scene)
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(scene) <= budget_words:
            return scene
        scene = dedupe_sentences(shorten(scene, budget_words))
    if count_words(scene) <= budget_words:
        return scene
    cut = first_sentences_within(scene, budget_words)
    if cut is None:
        sentences = split_sentences(scene)
        place = " ".join((sentences[0] if sentences else scene).split()[:budget_words])
        cut = clean(place.rstrip(".!?…,"))
    who = _capitalize_first(cast[0]) + "." if cast else ""
    both = f"{cut} {who}".strip()
    if len(split_sentences(cut)) == 1 and count_words(both) <= budget_words:
        return both
    return cut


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
        place = _translate_place(vision.place) or (sentences[0] if sentences else scene)
        if decision.cast:  # lugar + personaje conocido: corto y sin que ALIA improvise
            scene = f"{place} {_capitalize_first(decision.cast[-1])}."
        else:
            scene = _opening_from_vision(place, vision, budget_words)
    scene = apply_cast_labels(fit_opening(scene, decision.cast, budget_words), decision.cast)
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
            break
        text = shorten(text, budget_words)
    if count_words(text) > budget_words:
        text = first_sentences_within(text, budget_words) or text
    return apply_cast_labels(text, decision.cast)
