"""Noms de personatges des del diàleg.

1. `needs_extraction`: filtre barat (paraula amb majúscula que no comença frase).
2. `extract_names`: ALIA llista els noms propis de persones d'unes línies i marca si
   s'adrecen a algú (`addressed`) o qui parla se'n presenta (`self`).
3. `bind_name`: Gemini mira 1-2 fotogrames de la línia i diu a quina etiqueta del
   repartiment correspon el nom (o cap). Les observacions s'acumulen a VideoMemory
   (`record_evidence`); el nom només s'activa amb prou evidència consistent.
4. `apply_names`: a la frase final l'etiqueta es canvia pel nom amb article personal.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from backend.app.clients import aina
from backend.app.clients.gemini import describe_images
from backend.app.config import NAME_BIND_FRAME_FRACTIONS, NAME_EXTRACT_MAX_TOKENS
from backend.app.pipeline.dialogue import DialogueLine

log = logging.getLogger("descriu.pipeline")

BINDING_KINDS = ("addressed", "self")
WORD = re.compile(r"[\wÀ-ÿ'’·-]+")
SENTENCE_END = ".!?…¿¡"
VOWELS = "aeiouàèéíòóúhAEIOUÀÈÉÍÒÓÚH"
MASCULINE = re.compile(r"\b(?:home|noi|nen)\b", re.I)
FEMININE = re.compile(r"\b(?:dona|noia|nena)\b", re.I)
BIND_SCHEMA = {"type": "object",
               "properties": {"label": {"type": "string"}, "confidence": {"type": "number"}},
               "required": ["label", "confidence"]}


@dataclass(frozen=True)
class NameMention:
    index: int  # línia (de la llista donada) on apareix
    name: str
    kind: str  # "addressed" | "self" | "other"


def needs_extraction(text: str) -> bool:
    """Hi ha una paraula amb majúscula inicial que no és a inici de frase."""
    at_start = True
    for token in re.finditer(r"\S+", text):
        word = token.group(0)
        letters = WORD.search(word)
        if letters and not at_start and letters.group(0)[0].isupper():
            return True
        at_start = word[-1] in SENTENCE_END
    return False


def _parse_mentions(raw: str) -> list[NameMention]:
    start, end = raw.find("["), raw.rfind("]")
    items = json.loads(raw[start:end + 1])
    out = []
    for it in items:
        if isinstance(it, dict) and isinstance(it.get("name"), str) and it["name"].strip():
            out.append(NameMention(int(it.get("line", 0)), " ".join(it["name"].split()),
                                   str(it.get("kind", "other")).lower()))
    return out


def extract_names(texts: list[str]) -> list[NameMention]:
    """Noms propis de persones de les línies (només `addressed`/`self` serveixen per lligar)."""
    numbered = "\n".join(f"{i}: {t}" for i, t in enumerate(texts))
    prompt = (
        "Línies de diàleg numerades:\n" + numbered + "\n\n"
        "Retorna NOMÉS una llista JSON d'objectes {\"line\": número, \"name\": nom propi, \"kind\": ...} "
        "amb els noms propis de PERSONES presents a la conversa. kind = \"addressed\" si el nom és "
        "un vocatiu (algú s'adreça a aquesta persona, p. ex. «Bruno, això també va per tu»), "
        "\"self\" si qui parla es presenta (p. ex. «Sóc la Berta»), o \"other\" si només se'n parla. "
        "Ignora llocs, marques, personatges històrics o famosos que clarament no són presents "
        "(p. ex. «Sòcrates»). Si no n'hi ha cap, retorna []."
    )
    raw = aina.chat([{"role": "user", "content": prompt}], temperature=0.0,
                    max_tokens=NAME_EXTRACT_MAX_TOKENS)
    return [m for m in _parse_mentions(raw) if 0 <= m.index < len(texts)]


def bind_name(video: Path, line: DialogueLine, name: str, kind: str, cast: list[str],
              frames_dir: Path) -> tuple[str | None, float]:
    """(etiqueta del repartiment, confiança) de qui és `name` als fotogrames de la línia."""
    from backend.app.pipeline.vision import _extract_one

    frames_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for f in NAME_BIND_FRAME_FRACTIONS:
        t = line.start + (line.end - line.start) * f
        out = frames_dir / f"{video.stem}_name_{t:08.3f}s.jpg"
        if not out.exists():
            _extract_one(video, t, out)
        frames.append(out)
    who = "the person being spoken to" if kind == "addressed" else "the person who is speaking"
    prompt = (
        f'In these frames somebody says: "{line.text}". The name "{name}" is mentioned. '
        f"Who is {who}, i.e. who is called {name}? Known people labels: "
        f"{json.dumps(cast, ensure_ascii=False)}. Answer as JSON {{\"label\": <exactly one of the labels, "
        'or "none">, "confidence": 0-1}. Use "none" if the person is not clearly visible or unsure.'
    )
    data = json.loads(describe_images(frames, prompt, response_schema=BIND_SCHEMA))
    label = data.get("label")
    return (label if label in cast else None), float(data.get("confidence", 0.0))


# --- aplicació a la frase ----------------------------------------------------

def personal_article(name: str, label: str) -> str | None:
    """«en Bruno», «la Berta», «l'Anna», «n'Arnau»; None si no es coneix el gènere de l'etiqueta."""
    vowel = name[:1] in VOWELS
    if MASCULINE.search(label):
        return f"n'{name}" if vowel else f"en {name}"
    if FEMININE.search(label):
        return f"l'{name}" if vowel else f"la {name}"
    return None


def _capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _at_sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip()
    return not before or before[-1] in ".!?…"


def apply_names(text: str, names: dict[str, str], new_names: list[str]) -> str:
    """Canvia cada etiqueta amb nom actiu pel nom; el primer cop d'un nom nou manté l'aspecte."""
    for label, name in names.items():
        ref = personal_article(name, label)
        if ref is None:
            continue
        first = name in new_names
        pattern = re.compile(re.escape(label), re.I)
        done = False

        def repl(m: re.Match) -> str:
            nonlocal done
            phrase = f"{ref}, {label}" if first and not done else ref
            done = True
            return _capitalize_first(phrase) if _at_sentence_start(text, m.start()) else phrase
        text = pattern.sub(repl, text)
    return text
