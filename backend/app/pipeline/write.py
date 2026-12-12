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

from backend.app import config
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
from backend.app.pipeline.names import apply_names
from backend.app.pipeline.vision import VisionResult

log = logging.getLogger("descriu.pipeline")

TEXT_KEYWORDS = ("text", "title", "titles", "words", "letters", "lettering",
                 "credits", "caption", "captions", "writing", "logo")
TEXT_MENTION = re.compile(r"\b(?:" + "|".join(TEXT_KEYWORDS) + r")\b", re.IGNORECASE)

LITERAL_PREFIX = "Apareix el text:"
QUOTE_CHARS = " \t\"'«»“”‘’"

SYSTEM_PROMPT = (
    "Ets un audiodescriptor professional que segueix la norma UNE 153020. "
    "Escrius audiodescripcions per a persones cegues. Normes: una sola frase "
    "en català, en present i en tercera persona; descriu només el que es veu, "
    "sense interpretar emocions ni intencions i sense anticipar el que passarà; "
    "descriu el RESULTAT d'una acció (com va vestit algú, què hi ha ara) i no el seu inici; si la imatge contradiu o completa el diàleg, la imatge és el que importa; no identifiquis ningú pel rostre: anomena cada persona amb la seva etiqueta del "
    "repartiment o, si és nova, amb una descripció distintiva curta (roba, cabell, color, el que porta). Fes servir NOMÉS fets presents a la descripció: no "
    "afegeixis objectes, causes, conseqüències ni detalls que no hi siguin; en "
    "cas de dubte, ometeix-ho. Respon només amb la frase, sense cometes ni "
    "explicacions. Mai no escriguis «un home», «una dona», «una persona» ni «algú» tot sols, ni «l'home» ni «la dona» tot sols: "
    "usa l'etiqueta completa o una descripció distintiva."
)

CAST_RULE = (
    "Personatges ja presentats (etiquetes en català): {cast}. Si una persona de la descripció és "
    "una d'aquestes, usa EXACTAMENT la seva etiqueta; no diguis «un home» ni «una dona» si hi ha "
    "etiqueta. Si és una persona nova, fes servir una etiqueta curta i distintiva pel seu aspecte "
    "(roba, cabell, color, el que porta; p. ex. «la dona de l'abric vermell»), mai «un home»/«una dona»/«una persona»/«algú» tot sols. Exemple: amb l'etiqueta «la dona de l'abric vermell», "
    "escriu l'etiqueta sempre sencera (mai «l'home» tot sol): «La dona de l'abric vermell obre la porta.», no «Una dona obre la porta.»."
)

# (nombres del género, indefinido «un home», definido pelado «l'home»)
GENERIC_PEOPLE = (
    ("home|noi|nen", re.compile(r"\b(?:un)\s+(?:home|noi|nen)\b(?!\s+(?:amb|de|d'|vestit|que)\b)", re.I),
     re.compile(r"\b(?:l['’]|el\s+)(home|noi|nen)\b(?!\s+(?:amb|de|d'|vestit|que)\b)", re.I), "un"),
    ("dona|noia|nena", re.compile(r"\b(?:una)\s+(?:dona|noia|nena)\b(?!\s+(?:amb|de|d'|vestida|que)\b)", re.I),
     re.compile(r"\b(?:la\s+)(dona|noia|nena)\b(?!\s+(?:amb|de|d'|vestida|que)\b)", re.I), "una"),
)


def _capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _at_sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip()
    return not before or before[-1] in ".!?…"


def _tail_pattern(label: str) -> str:
    """Regex opcional con el resto de la etiqueta, para no duplicarlo si ALIA ya lo escribió a medias."""
    pattern = ""
    for word in reversed(label.split()[1:]):
        pattern = rf"(?:\s+{re.escape(word)}{pattern})?"
    return pattern


def _sub_generic(text: str, generic: re.Pattern, label: str, protect=lambda x: x) -> str:
    """Sustituye la frase genérica por la etiqueta (con mayúscula al empezar frase).

    `protect` esconde la etiqueta ya puesta para que las pasadas siguientes no la vuelvan a sustituir.
    """
    generic = re.compile(generic.pattern + _tail_pattern(label), generic.flags)
    return generic.sub(lambda m: protect(_capitalize_first(label) if _at_sentence_start(text, m.start()) else label),
                       text)


def _bare_to_indefinite(text: str, bare: re.Pattern, article: str) -> str:
    """«l'home» pelado -> «un home» la primera vez y «un altre home» las siguientes."""
    other = "altre" if article == "un" else "altra"
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        count += 1
        noun = m.group(1).lower()
        phrase = f"{article} {noun}" if count == 1 else f"{article} {other} {noun}"
        return _capitalize_first(phrase) if _at_sentence_start(text, m.start()) else phrase
    return bare.sub(repl, text)


TAIL_WORD = re.compile(r"\s*(\w+['’]|\w+)")
TAIL_CONNECTORS = frozenset({"i", "amb", "de", "d'", "d’", "del", "en", "la", "el", "l'", "l’", "les", "els"})


def _consume_tail(tail: str, rest: list[str]) -> tuple[int, bool]:
    """Caracteres de `tail` que ya dicen (en otra forma) el resto de la etiqueta («i l'abric vermell») y si lo
    que sigue es un modificador propio del texto (preposición/«i») que no es de la etiqueta."""
    tokens = (m.group(1).casefold() for m in TAIL_WORD.finditer(" ".join(rest)))
    content = {w for w in tokens if w not in TAIL_CONNECTORS}
    pos = used = 0
    own_modifier = False
    while (m := TAIL_WORD.match(tail, pos)):
        word = m.group(1).casefold()
        if word in TAIL_CONNECTORS:
            own_modifier = own_modifier or pos == 0
        elif word in content:
            used = m.end()
        else:
            break
        pos = m.end()
    return used, own_modifier and used == 0


def _complete_partial_label(text: str, label: str, hide) -> str:
    """Completa una etiqueta escrita a medias («l'home calb» por «l'home calb amb camisa grisa»).

    Si tras el trozo ya viene el resto de la etiqueta con otra forma («... cavall l'abric vermell»), se
    sustituye todo por la etiqueta (sin duplicar); si lo que viene es otro modificador propio («la dona de la
    cua» frente a «la dona amb ulleres»), no se toca: sería otra persona.
    """
    words = label.split()
    for k in range(len(words) - 1, 1, -1):
        prefix = re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words[:k]) + r"(?!\w)", re.I)
        out, pos = [], 0
        for m in prefix.finditer(text):
            used, foreign = _consume_tail(text[m.end():], words[k:])
            if foreign or (used == 0 and words[k - 1].casefold() in TAIL_CONNECTORS):
                # el trozo acaba en preposición («l'home alt amb») y sigue otro rasgo («camisa granat»):
                # es otra descripción; completarla daría «amb armilla verda camisa granat»
                continue
            out += [text[pos:m.start()], hide(label if m.group(0)[:1].islower() else _capitalize_first(label))]
            pos = m.end() + used
        text = "".join(out) + text[pos:] if out else text
    return text


def apply_cast_labels(text: str, cast: list[str], force: bool = False) -> str:
    """Pone la etiqueta del reparto donde ALIA escribe «un home»/«l'home» sin modificador (no en el camino simple).

    Solo si es inequívoco: exactamente una etiqueta de ese género (y, para el definido pelado,
    una sola aparición); si no, el definido pelado vuelve a indefinido («un home», «un altre home»).
    Las etiquetas ya presentes en el texto no se tocan. `force` aplica también con KEY_PATH="simple".
    """
    if config.KEY_PATH == "simple" and not force:
        return text
    kept: list[str] = []

    def hide(value: str) -> str:
        kept.append(value)
        return f"\x00{len(kept) - 1}\x00"
    for label in cast:
        text = re.sub(re.escape(label), lambda m: hide(m.group(0)), text, flags=re.I)
    for label in cast:
        text = _complete_partial_label(text, label, hide)
    for nouns, indefinite, bare, article in GENERIC_PEOPLE:
        labels = [c for c in cast if re.search(rf"\b(?:{nouns})\b", c, re.I)]
        if len(labels) == 1:
            text = _sub_generic(text, indefinite, labels[0], hide)
        if len(labels) == 1 and len(bare.findall(text)) == 1:
            text = _sub_generic(text, bare, labels[0], hide)
        else:
            text = _bare_to_indefinite(text, bare, article)
    return re.sub("\x00(\\d+)\x00", lambda m: kept[int(m.group(1))], text)


# Sujetos genéricos sin rasgo distintivo: «un home», «una dona», «una persona», «algú», «l'home» pelado...
_PEOPLE_NOUNS = "home|dona|persona|noi|noia|nen|nena|senyor|senyora"
_MODIFIERS = ("amb|de|del|dels|vestit|vestida|que|alt|alta|baix|baixa|gran|jove|ros|rossa|calb|calba|"
              "vell|vella|moreno|morena|prim|prima|gras|grassa|barbut|barbuda|pelut|pelada|negre|blanc|blanca")
GENERIC_SUBJECT = re.compile(
    rf"\b(?:(?:un|una)\s+(?:(?:altre|altra)\s+)?|(?:l['’]|(?:el|la)\s+))({_PEOPLE_NOUNS})\b"
    rf"(?!\s+(?:(?:{_MODIFIERS})(?!\w)|d['’]))|\b(algú)\b", re.I)
_MASCULINE_NOUNS = ("home", "noi", "nen", "senyor")
_FEMININE_NOUNS = ("dona", "noia", "nena", "senyora")


def _generic_matches(text: str, labels: tuple[str, ...] | list[str] = ()) -> list[re.Match]:
    """Coincidencias genéricas; las etiquetas conocidas se tapan antes para no tomarlas por genéricas."""
    masked = text
    for label in labels:
        masked = re.sub(re.escape(label), lambda m: "\x01" * len(m.group(0)), masked, flags=re.I)
    return list(GENERIC_SUBJECT.finditer(masked))


def generic_people(text: str, labels: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Sujetos genéricos del texto («un home», «una dona», «algú», «l'home» pelado) sin un rasgo distintivo
    detrás («amb», «de», «vestit», «alt»...). `labels` (etiquetas del reparto) no cuentan como genéricos."""
    return [m.group(0) for m in _generic_matches(text, labels)]


def _label_gender(label: str) -> str:
    if re.search(rf"\b(?:{'|'.join(_MASCULINE_NOUNS)})\b", label, re.I):
        return "m"
    if re.search(rf"\b(?:{'|'.join(_FEMININE_NOUNS)})\b", label, re.I):
        return "f"
    return ""


def substitute_generic(text: str, decision: Decision, people: list[str] | tuple[str, ...] = ()) -> str:
    """Si queda un sujeto genérico y `people` contiene exactamente una etiqueta del reparto, la pone en su
    lugar (el primer genérico, con mayúscula al empezar frase); si no, deja el texto y lo registra."""
    matches = _generic_matches(text, decision.cast)
    if not matches:
        return text
    cast = {" ".join(c.casefold().split()): c for c in decision.cast}
    labels = list(dict.fromkeys(cast[k] for p in people if (k := " ".join(p.casefold().split())) in cast))
    first = matches[0]
    noun = (first.group(1) or "").lower()
    gender = "m" if noun in _MASCULINE_NOUNS else "f" if noun in _FEMININE_NOUNS else ""
    if len(labels) == 1 and not (gender and _label_gender(labels[0]) not in ("", gender)):
        label = _capitalize_first(labels[0]) if _at_sentence_start(text, first.start()) else labels[0]
        return text[:first.start()] + label + text[first.end():]
    log.info("write: persona genèrica sense etiqueta a %r: %s", text, [m.group(0) for m in matches])
    return text


# Frase de etiqueta sin artículo («Home jove amb samarreta verda es toca el canell.»): se le pone el artículo
# para que la etiqueta del reparto la reconozca (y, si tiene nombre, pase a ser el nombre).
_ARTICLELESS = re.compile(r"^(home|dona|noi|noia|nen|nena|guerrer|guerrera|monstre|senyor|senyora)\b", re.I)
_ARTICLE_FOR = {"home": "L'", "dona": "La ", "noi": "El ", "noia": "La ", "nen": "El ", "nena": "La ",
                "guerrer": "El ", "guerrera": "La ", "monstre": "El ", "senyor": "El ", "senyora": "La "}


def add_missing_article(text: str) -> str:
    """«Home jove ...» -> «L'home jove ...», «Guerrer lluita ...» -> «El guerrer lluita ...» (solo al inicio)."""
    m = _ARTICLELESS.match(text)
    if not m:
        return text
    noun = m.group(1).lower()
    return _ARTICLE_FOR[noun] + noun + text[m.end():]


def personalize(text: str, decision: Decision, people: list[str] | tuple[str, ...] = (),
                force: bool = False) -> str:
    """Etiquetas del reparto, nombres con su artículo y, si queda un genérico, la etiqueta única de la escena."""
    text = add_missing_article(text)
    text = apply_names(apply_cast_labels(text, decision.cast, force), decision.names, decision.new_names,
                       decision.name_genders)
    return substitute_generic(text, decision, people)


NAMES_SYSTEM_EXTRA = (
    " Excepció: pots usar els noms de personatges que se't donin explícitament; "
    "no en nomenis cap altre."
)


def budget_words(gap: Gap, mode: str) -> int:
    """Palabras que caben: fijo en pausa; en duck, las que se dicen en el hueco.

    Con ENGINE_V4 se cuenta a AD_WORDS_PER_SECOND y en huecos cortos (< SHORT_SLOT_SECONDS) se escribe
    una etiqueta: tope SHORT_SLOT_MAX_WORDS y mínimo 2.
    """
    if mode == "pause":
        return PAUSE_MAX_WORDS
    if not config.ENGINE_V4:
        return max(1, math.floor(WORDS_PER_SECOND * gap.duration))
    words = math.floor(config.AD_WORDS_PER_SECOND * gap.duration)
    if gap.duration < config.SHORT_SLOT_SECONDS:
        return max(2, min(words, config.SHORT_SLOT_MAX_WORDS))
    return max(1, words)


def is_label_budget(budget_words: int) -> bool:
    """(v4) Presupuesto de etiqueta (hueco corto): SHORT_SLOT_MAX_WORDS palabras o menos."""
    return config.ENGINE_V4 and budget_words <= config.SHORT_SLOT_MAX_WORDS


def count_words(text: str) -> int:
    return len(text.split())


def clean(text: str) -> str:
    """Primera línea no vacía, sin comillas ni espacios de más y acabada en punto."""
    lines = (line.strip(QUOTE_CHARS) for line in text.splitlines())
    first = next((line for line in lines if line), "")
    if first and first[-1] not in ".!?…":
        first += "."
    return first


def mechanical(text: str) -> str:
    """Única limpieza que recibe una frase ya escrita en catalán: sin comillas, con punto y números en palabras."""
    from backend.app.pipeline.tts import numbers_to_words

    return numbers_to_words(clean(text))


def translate_literal(description: str, budget_words: int) -> str:
    """Traducción literal al catalán de la descripción inglesa de un momento clave (sin añadir nada)."""
    text = clean(aina.chat(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": ("Tradueix al català, literalment i en present: tradueix, no afegeixis res. "
                                       f"Màxim {budget_words} paraules. Respon només amb la frase.\n\n{description}")}],
        temperature=0.0, max_tokens=WRITE_MAX_TOKENS))
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(text) <= budget_words:
            break
        text = shorten(text, budget_words)
    return text


def _cast_line(decision: Decision) -> str:
    if not decision.cast:
        return ""
    return CAST_RULE.format(cast="; ".join(f"«{c}»" for c in decision.cast)) + "\n"


def _dialogue_line(decision: Decision) -> str:
    if not decision.dialogue:
        return ""
    return f"Diàleg que se sent ara: «{decision.dialogue}». No repeteixis el que es diu.\n"


def _people_lines(vision: VisionResult) -> str:
    if not vision.people:
        return ""
    return f"Persones rellevants ara (anglès): {'; '.join(vision.people)}\n"


def _scene_line(vision: VisionResult, decision: Decision) -> str:
    """Escena nueva: la frase empieza por el lugar."""
    if not (decision.new_scene and vision.place):
        return ""
    return (f"L'escena canvia: comença la frase pel lloc nou (en anglès: {vision.place}), "
            "p. ex. «Al carrer, ...», dins del màxim de paraules.\n")


V4_STYLE_LINE = ("Frases simples subjecte-verb-complement, en present, sense interpretar ni adjectius de més. "
                 "Prioritza l'acció o la reacció visible.\n")
V4_KNOWN_PLACE_LINE = "No diguis on són: el lloc ja és conegut. Explica què fan.\n"


def _v4_lines(decision: Decision) -> str:
    """(v4) Estilo de la AD profesional; el lugar solo se dice al empezar una escena (o en la apertura)."""
    if not config.ENGINE_V4:
        return ""
    known = "" if decision.new_scene or decision.opening else V4_KNOWN_PLACE_LINE
    return known + V4_STYLE_LINE


def _names_line(names: tuple[str, ...]) -> str:
    return (
        "\nPersonatges possibles (usa exactament aquests noms en català si la descripció "
        f"els menciona): {', '.join(names)}. Posa l'article personal correcte («en Goku», "
        "«la Bulma») només si encaixa. No anomenis ningú que no aparegui a la descripció."
    )


def _label_prompt(vision: VisionResult, decision: Decision, budget_words: int,
                  names: tuple[str, ...] = ()) -> list[dict]:
    """(v4) Hueco muy corto: etiqueta de 2-4 palabras (sujeto + verbo en present)."""
    user = (
        f"{_cast_line(decision)}"
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision)}"
        f"Hi ha molt poc temps: escriu una etiqueta de 2 a {budget_words} paraules, màxim absolut "
        f"{budget_words}: subjecte + verb en present, sense articles ni farciment, amb el fet més "
        "concret que es veu. Exemples: «Entra la Laura.», «S'apaga el llum.», «Ell somriu.». "
        "Mai no diguis que algú parla, diu o conversa: això ja se sent. Usa només fets de la descripció."
    )
    system = SYSTEM_PROMPT
    if names:
        system += NAMES_SYSTEM_EXTRA
        user += _names_line(names)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_prompt(vision: VisionResult, decision: Decision,
                 budget_words: int, names: tuple[str, ...] = ()) -> list[dict]:
    """Mensajes para ALIA (el texto en pantalla literal no pasa por aquí)."""
    if is_label_budget(budget_words):
        return _label_prompt(vision, decision, budget_words, names)
    target = max(1, budget_words - WRITE_WORD_MARGIN)
    user = (
        f"{_cast_line(decision)}{_dialogue_line(decision)}"
        f"Descripció de l'escena (en anglès): {vision.description}\n"
        f"{_people_lines(vision)}{_scene_line(vision, decision)}{_v4_lines(decision)}"
        f"Escriu l'audiodescripció en català amb unes {target} paraules; "
        f"el màxim absolut és {budget_words} paraules. Usa només fets de la descripció."
    )
    system = SYSTEM_PROMPT
    if names:
        system += NAMES_SYSTEM_EXTRA
        user += _names_line(names)
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def shorten(text: str, budget_words: int) -> str:
    """Pide una versión más corta: quita detalles secundarios, sin añadir nada."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Aquesta audiodescripció té {count_words(text)} paraules i el màxim "
            f"és exactament {budget_words}. Escurça-la: elimina els detalls "
            "secundaris (adjectius, llocs) i conserva subjecte i acció. Conserva sencers els noms "
            "de persona i l'etiqueta de cada persona (mai «l'home», «la dona», «un home» o «una dona» tot sols). "
            f"No afegeixis res nou. Respon només amb la frase.\n\n{text}"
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
        "p. ex. \"Una plaça de mercat.\"; després, en una segona frase obligatòria, qui hi ha i els elements visibles que importen per a la història (sense avançar què passarà). "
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
    """Lugar de la visión (inglés) como frase corta en catalán: «Una plaça de mercat.»; vacío si no hay."""
    if not place.strip():
        return ""
    raw = aina.chat(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": (
             f"Tradueix al català aquest lloc com una frase nominal curta acabada en punt, "
             f"p. ex. «Una plaça de mercat.»: {place}")}],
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


def _fit_draft(draft: str, budget_words: int) -> str:
    """El borrador determinista recortado por frases enteras al presupuesto (como mínimo, la primera)."""
    if count_words(draft) <= budget_words:
        return draft
    return first_sentences_within(draft, budget_words) or " ".join(draft.split()[:budget_words])


MIN_WORD_LEN = 4
DRAFT_KEPT_FRACTION = 0.8  # fracción de las palabras con contenido del borrador que el pulido debe conservar


def _keeps_draft(polished: str, draft: str) -> bool:
    """El pulido conserva (casi) todas las palabras con contenido del borrador: solo cambia la forma."""
    words = lambda t: {w for w in re.findall(r"\w+", t.casefold()) if len(w) >= MIN_WORD_LEN}  # noqa: E731
    wanted = words(draft)
    return not wanted or len(wanted & words(polished)) / len(wanted) >= DRAFT_KEPT_FRACTION


def _polish_opening(draft: str, budget_words: int, cast: list[str]) -> str:
    """ALIA solo pule el borrador (sin añadir ni quitar hechos); si no cabe o el fact check contra el
    borrador (la ambientación de la historia) falla, se queda el borrador."""
    from backend.app.pipeline.factcheck import is_grounded

    try:
        polished = clean(aina.chat(
            [{"role": "system", "content": SYSTEM_PROMPT},
             {"role": "user", "content": (
                 "Revisa aquesta obertura d'una audiodescripció perquè soni natural en català, SENSE afegir "
                 "ni treure cap fet, nombre ni etiqueta de persona (mantén les etiquetes tal qual). "
                 f"Màxim {budget_words} paraules, mateixes frases curtes. Respon només amb el text.\n\n{draft}")}],
            temperature=0.0, max_tokens=WRITE_MAX_TOKENS))
        ok = (polished and count_words(polished) <= budget_words and _keeps_draft(polished, draft)
              and is_grounded(VisionResult(description=draft), polished, cast))
    except Exception as exc:  # noqa: BLE001
        log.warning("write: el polit de l'obertura ha fallat (%s); es manté l'esborrany", exc)
        return draft
    return polished if ok else draft


def _write_opening_from_setting(vision: VisionResult, decision: Decision, budget_words: int) -> str:
    return _polish_opening(_fit_draft(vision.opening_draft, budget_words), budget_words, decision.cast)


def _write_opening(vision: VisionResult, decision: Decision, budget_words: int) -> str:
    """Apertura: lugar + personas (+ texto en pantalla literal si cabe; si no, solo el texto)."""
    literal = ""
    if config.ENGINE_V4 and config.KEY_PATH == "simple" and vision.opening_ca.strip():
        return _v4_opening(vision, budget_words)
    if vision.on_screen_text.strip():
        literal = clean(LITERAL_PREFIX + " " + " ".join(vision.on_screen_text.split()))
        budget_words -= count_words(literal)
        if budget_words < OPENING_MIN_SCENE_WORDS:
            return literal
    if config.KEY_PATH == "simple" and vision.opening_ca.strip():
        return f"{_fit_draft(mechanical(vision.opening_ca), budget_words)} {literal}".strip()
    if vision.opening_draft.strip():
        return f"{_write_opening_from_setting(vision, decision, budget_words)} {literal}".strip()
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


OPENING_V4_SLACK_WORDS = 6  # (v4) la frase de la historia puede pasar del presupuesto esto antes de cortarla


def _v4_opening(vision: VisionResult, budget_words: int) -> str:
    """(v4) Apertura de la historia sin cortes a media frase: el rótulo de cadena (3cat, TV3...) no se lee,
    el texto en pantalla solo se añade si cabe entero, y la frase se corta por frases enteras o, si es una
    sola, se deja entera si no pasa de OPENING_V4_SLACK_WORDS palabras del presupuesto."""
    from .vision import is_ignored_text

    scene = mechanical(vision.opening_ca)
    on_screen = " ".join(vision.on_screen_text.split())
    literal = clean(f"{LITERAL_PREFIX} {on_screen}") if on_screen and not is_ignored_text(on_screen) else ""
    if literal and count_words(scene) + count_words(literal) <= budget_words + OPENING_V4_SLACK_WORDS:
        return f"{scene} {literal}"
    if count_words(scene) <= budget_words + OPENING_V4_SLACK_WORDS:
        return scene
    return first_sentences_within(scene, budget_words) or scene


def write(vision: VisionResult, decision: Decision, budget_words: int, names: tuple[str, ...] = ()) -> str:
    """Redacta la frase en catalán; acorta con reintentos y, si no basta, recorta por frases."""
    if decision.opening:
        return _write_opening(vision, decision, budget_words)
    if vision.on_screen_text.strip() and (
            decision.tipo == "text" or _describes_text(vision.description)):
        normalized = " ".join(vision.on_screen_text.split())
        return clean(f"{LITERAL_PREFIX} {normalized}")
    if mentions_text_without_content(vision):
        log.info("write: la descripción menciona texto sin contenido legible; se omite")
        return ""
    raw = aina.chat(build_prompt(vision, decision, budget_words, tuple(names)),
                    temperature=0.1, max_tokens=WRITE_MAX_TOKENS)
    text = clean(raw)
    for _ in range(WRITE_MAX_SHORTEN_TRIES):
        if count_words(text) <= budget_words:
            break
        text = shorten(text, budget_words)
    if count_words(text) > budget_words:
        text = first_sentences_within(text, budget_words) or text
    if config.ENGINE_V4 and only_talking(text):
        log.info("write: la frase només diu que algú parla (%s); es descarta", text)
        return ""
    return personalize(text, decision, vision.people)


TALK_ONLY = re.compile(r"^\W*(?:\S+\s+){0,4}?(?:parla|parlen|diu|diuen|conversa|conversen|xerra|xerren)"
                       r"(?:\s+(?:amb|a)\s+\S+(?:\s+\S+)?)?\W*$", re.IGNORECASE)


def only_talking(text: str) -> bool:
    """(v4) ¿La frase solo dice que alguien habla? («Josep Lopes parla.»): sobra, el diálogo ya se oye."""
    return bool(TALK_ONLY.match(text.strip()))


STRICT_REWRITE = (
    "Aquesta frase conté coses que NO són a la descripció. Reescriu-la fent servir "
    "EXCLUSIVAMENT fets literals de la descripció; si dubtes d'un detall, ometeix-lo."
)


def rewrite_strict(vision: VisionResult, decision: Decision, budget_words: int, bad: str) -> str:
    """Segunda redacción más estricta tras un fact check fallido."""
    messages = build_prompt(vision, decision, budget_words)
    messages[-1] = {**messages[-1], "content": f"{messages[-1]['content']}\n\n{STRICT_REWRITE}\n"
                                              f"Frase rebutjada: {bad}"}
    text = clean(aina.chat(messages, temperature=0.0, max_tokens=WRITE_MAX_TOKENS))
    if count_words(text) > budget_words:
        text = first_sentences_within(text, budget_words) or shorten(text, budget_words)
    return personalize(text, decision, vision.people)
