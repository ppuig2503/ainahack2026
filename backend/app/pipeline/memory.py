"""Memoria por vídeo: lugar actual y personajes ya presentados.

Se construye en la fase secuencial (decisión), así que cada hueco ve lo que han
dejado los anteriores. Es un contenedor mutable a propósito: `process_gaps` lo
actualiza en sitio y el llamador (streaming) lo lee al terminar para guardarlo.

- Cambio de escena: el `place` de la visión difiere del guardado. Cadenas
  iguales (sin mayúsculas/espacios) son el mismo lugar sin llamar a nadie; si
  difieren, una pregunta sí/no a CatDecide decide.
- Reparto (`cast`): etiquetas cortas en catalán. Visión da las personas en inglés;
  solo las etiquetas inglesas NUNCA vistas (`seen`) pasan por una llamada a ALIA
  que reutiliza etiquetas existentes o añade una nueva. Si falla, el reparto no cambia.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from backend.app.clients import aina
from backend.app.config import (CAST_MAX, CAST_MAX_TOKENS, NAME_LINES_MAX, NAME_MIN_EVIDENCE,
                                SEEN_PEOPLE_MAX)
from backend.app.pipeline.decide import _is_true

log = logging.getLogger("descriu.pipeline")

PLACE_QUESTION = {
    "diferent": {
        "type": "noul",
        "instructions": "Segons l'estat, el lloc nou és un lloc diferent del lloc anterior "
                        "(una altra sala, un altre espai o un altre indret)?",
    }
}


@dataclass
class VideoMemory:
    place: str | None = None
    cast: list[str] = field(default_factory=list)
    seen: list[str] = field(default_factory=list)  # etiquetas inglesas de personas ya procesadas
    names: dict[str, str] = field(default_factory=dict)  # etiqueta -> nombre (solo activos)
    name_evidence: dict[str, dict[str, int]] = field(default_factory=dict)  # etiqueta -> nombre -> veces
    introduced: list[str] = field(default_factory=list)  # nombres ya presentados con su aspecto
    name_lines: list[float] = field(default_factory=list)  # inicio de líneas de diálogo ya procesadas
    name_misses: dict[str, int] = field(default_factory=dict)  # nombre -> respuestas «none»
    pending: list[dict[str, Any]] = field(default_factory=list)  # eventos sin decir (motor de eventos)
    cast_fixed: bool = False  # el reparto viene de la pasada de historia: no se amplía por hueco
    introduced_people: list[str] = field(default_factory=list)  # etiquetas/nombres de personas ya presentadas al oyente
    name_genders: dict[str, str] = field(default_factory=dict)  # nombre -> "m"/"f" (de la pasada de historia)
    said: list[str] = field(default_factory=list)  # frases ya dichas en la escena actual (antirrepetición)

    def to_json(self) -> dict[str, Any]:
        return {"place": self.place, "cast": list(self.cast), "seen": list(self.seen),
                "names": dict(self.names), "name_evidence": {k: dict(v) for k, v in self.name_evidence.items()},
                "introduced": list(self.introduced), "name_lines": list(self.name_lines),
                "name_misses": dict(self.name_misses),
                "pending": [dict(e) for e in self.pending], "cast_fixed": self.cast_fixed,
                "introduced_people": list(self.introduced_people), "name_genders": dict(self.name_genders),
                "said": list(self.said)}

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> "VideoMemory":
        data = data or {}
        return cls(data.get("place"), list(data.get("cast", [])), list(data.get("seen", [])),
                   dict(data.get("names", {})),
                   {k: dict(v) for k, v in data.get("name_evidence", {}).items()},
                   list(data.get("introduced", [])), list(data.get("name_lines", [])), dict(data.get("name_misses", {})),
                   [dict(e) for e in data.get("pending", [])], bool(data.get("cast_fixed", False)),
                   list(data.get("introduced_people", [])), dict(data.get("name_genders", {})),
                   list(data.get("said", [])))

    def copy(self) -> "VideoMemory":
        return VideoMemory.from_json(self.to_json())


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def same_text(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


def places_differ(previous: str, new: str) -> bool:
    """Pregunta a CatDecide si `new` es un lugar distinto de `previous` (solo si las cadenas difieren)."""
    state = json.dumps({"lloc_anterior": previous, "lloc_nou": new}, ensure_ascii=False)
    return _is_true(aina.decide(state, PLACE_QUESTION)["diferent"])


def merge_cast(cast: list[str], new_people: list[str]) -> list[str]:
    """Reparto nuevo: reutiliza etiquetas de `cast` si es la misma persona y añade las nuevas."""
    prompt = (
        "Etiquetes de personatges ja presentats (català): "
        f"{json.dumps(cast, ensure_ascii=False)}\n"
        f"Persones noves descrites (anglès): {json.dumps(new_people, ensure_ascii=False)}\n"
        "Retorna NOMÉS una llista JSON amb les etiquetes finals en català. Si una persona nova és "
        "la mateixa que una etiqueta existent, conserva l'etiqueta existent tal qual; si no, afegeix "
        "una etiqueta curta i definida, p. ex. \"la dona de l'abric vermell\". "
        "No identifiquis ningú pel rostre ni afegeixis detalls que no hi siguin."
    )
    raw = aina.chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=CAST_MAX_TOKENS)
    start, end = raw.find("["), raw.rfind("]")
    labels = json.loads(raw[start:end + 1])
    clean = [" ".join(x.split()) for x in labels if isinstance(x, str) and x.strip()]
    if not clean:
        raise ValueError(f"Reparto vacío: {raw[:200]!r}")
    return clean[-CAST_MAX:]


def remember_seen(seen: list[str], people: list[str]) -> list[str]:
    return [*seen, *people][-SEEN_PEOPLE_MAX:]


def active_names(evidence: dict[str, dict[str, int]]) -> dict[str, str]:
    """Etiqueta -> nombre con >= NAME_MIN_EVIDENCE observaciones y sin ninguna que lo contradiga.

    Contradicción: la etiqueta tiene evidencia de otro nombre, o el nombre de otra etiqueta.
    """
    out: dict[str, str] = {}
    for label, per_name in evidence.items():
        if len(per_name) != 1:
            continue
        name, count = next(iter(per_name.items()))
        if count >= NAME_MIN_EVIDENCE and sum(name in p for p in evidence.values()) == 1:
            out[label] = name
    return out


def record_evidence(memory: VideoMemory, label: str, name: str) -> None:
    """Suma una observación (etiqueta, nombre) y recalcula los nombres activos."""
    per_name = memory.name_evidence.setdefault(label, {})
    per_name[name] = per_name.get(name, 0) + 1
    # los nombres de la pasada de historia (sin evidencia por etiqueta) se conservan
    kept = {l: n for l, n in memory.names.items() if l not in memory.name_evidence}
    memory.names = {**kept, **active_names(memory.name_evidence)}


def remember_lines(done: list[float], starts: list[float]) -> list[float]:
    return [*done, *starts][-NAME_LINES_MAX:]


def people_hint(memory: VideoMemory) -> str:
    """Texto en inglés para los prompts de Gemini con el reparto (etiquetas catalanas, nombres si se conocen).

    Vacío si no hay reparto."""
    if not memory.cast:
        return ""
    lines = ["People in this video (Catalan labels; when one of them appears, put their EXACT label in"
             ' "people" and refer to them in the description by their name if given, else by the exact label):']
    for label in memory.cast:
        name = memory.names.get(label)
        lines.append(f"- «{label}» = {name}" if name else f"- «{label}»")
    if memory.introduced_people:
        lines.append("Already introduced to the listener: " + "; ".join(memory.introduced_people))
    return "\n".join(lines)


def add_introduced(memory: VideoMemory, *items: str) -> None:
    known = {_norm(x) for x in memory.introduced_people}
    for item in items:
        if item.strip() and _norm(item) not in known:
            memory.introduced_people.append(item)
            known.add(_norm(item))


def mark_introduced(memory: VideoMemory, texts: list[str]) -> None:
    """Marca como presentada a cada persona (etiqueta del reparto o nombre) que aparece en algún texto final."""
    blob = _norm(" ".join(texts))
    if not blob:
        return
    for label in memory.cast:
        if _norm(label) in blob:
            add_introduced(memory, label)
    for label, name in memory.names.items():
        if _norm(name) and re.search(rf"(?<!\w){re.escape(_norm(name))}(?!\w)", blob):
            add_introduced(memory, label, name)


# --- antirrepetición -------------------------------------------------------------------------------

SAID_MAX = 12  # frases recordadas de la escena actual
REPEAT_MIN_OVERLAP = 0.6  # fracción de palabras con contenido de la frase nueva que ya se dijeron en una anterior
REPEAT_MIN_WORDS = 3
_STOP = frozenset("""a al als amb de del dels d en el els la les l i o u un una uns unes que es s se li hi per
    sobre sota davant darrere mentre cap tot tota tots totes seu seva seus seves el seu la seva molt més ja
    és són està estan ho na n també com on""".split())
# verbos de hablar: «xerren» y «parlen» dicen lo mismo
_SAME = {"xerra": "parla", "xerren": "parla", "parlen": "parla", "conversa": "parla", "conversen": "parla",
         "diu": "parla", "diuen": "parla"}
_WORD = re.compile(r"[a-zà-ÿ·]+", re.I)


def content_words(text: str) -> set[str]:
    """Palabras con contenido (minúsculas, sin artículos ni preposiciones; verbos de hablar unificados)."""
    words = (w.casefold().replace("l·l", "ll") for w in _WORD.findall(text.replace("'", " ").replace("’", " ")))
    return {_SAME.get(w, w) for w in words if w not in _STOP and len(w) > 1}


def repeats(text: str, said: list[str]) -> str | None:
    """Frase ya dicha que la nueva repite (o None): casi todas sus palabras con contenido ya se dijeron en ella."""
    new = content_words(text)
    if len(new) < REPEAT_MIN_WORDS:
        return None
    for old in said:
        if len(new & content_words(old)) / len(new) >= REPEAT_MIN_OVERLAP:
            return old
    return None


def remember_said(memory: "VideoMemory", text: str, new_scene: bool = False) -> None:
    """Apunta una frase dicha; un cambio de escena empieza la lista de nuevo (otra escena puede repetir acción)."""
    if new_scene:
        memory.said = []
    memory.said = [*memory.said, text][-SAID_MAX:]
