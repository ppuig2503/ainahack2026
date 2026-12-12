"""Lista 1 del motor de dos listas: eventos visuales de una ventana de vídeo.

Una sola llamada a Gemini por ventana (~EVENT_WINDOW_SECONDS): una graella ordenada en el
tiempo de EVENT_GRID_FRAMES fotogramas con su hora, más el diálogo con tiempos. La respuesta es
JSON estricto con hasta EVENTS_PER_WINDOW eventos [{t, description, on_screen_text, importance,
place, people}]. Las reglas (sin identificar, sin interpretar, solo texto prominente) son las de
la visión por hueco (`vision.base_rules`).
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .. import config
from ..clients.gemini import describe_images
from ..config import EVENT_GRID_COLUMNS, EVENT_GRID_FRAMES, EVENTS_PER_WINDOW
from .dialogue import DialogueLine, lines_overlapping
from .lookback import build_grid, format_time, pick_times
from .vision import base_rules, clean_on_screen_text, is_ignored_text

log = logging.getLogger("descriu.pipeline")
MAX_IMPORTANCE = 3
WINDOW_MARGIN = 1.0  # s; tolerancia al validar que `t` cae dentro de la ventana

EVENT_SCHEMA = {
    "type": "object",
    "properties": {"events": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "t": {"type": "number"},
            "description": {"type": "string"},
            "on_screen_text": {"type": "string"},
            "importance": {"type": "integer"},
            "place": {"type": "string"},
            "people": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["t", "description", "on_screen_text", "importance", "place", "people"],
    }}},
    "required": ["events"],
}

# Tipo de evento (v4): las acciones y reacciones breves ganan a las descripciones estáticas.
EVENT_KINDS = ("action", "reaction", "appearance", "place", "object", "text", "entrance")
DEFAULT_EVENT_KIND = "action"
# Regla del prompt de eventos con ENGINE_V4 (como la AD profesional: acciones y reacciones, el lugar solo
# al cambiar de escena, frases simples).
KIND_RULE = (
    "Prefer actions and brief visible reactions (who enters or leaves, what they do, who they look at, a"
    " visible reaction such as smiling or looking surprised) over static descriptions. Mention the place in"
    " the description only when the scene or location changes. Each description is one simple"
    " subject-verb-object sentence, present tense, with no adjectives that are not needed. \"kind\" ="
    " \"action\" (someone does something, enters, leaves, moves, handles an object), \"reaction\" (a brief"
    " visible reaction: smiles, looks surprised, turns to look at someone), \"appearance\" (how someone looks"
    " or is dressed), \"place\" (where the scene is, a new location), \"object\" (a relevant object or"
    " detail that is shown), \"text\" (on-screen text), \"entrance\" (a person NOT seen before in the video"
    " appears: walks in through a door, arrives, or a cut reveals new people; the description says who appears"
    " and how: from where or through what, and how they look (clothes, hair, what they carry), and that"
    " person goes in \"people\"; never mark as entrance someone listed as already introduced)."
)


def with_kind(schema: dict[str, Any]) -> dict[str, Any]:
    """Copia del schema de eventos con el campo `kind` (enum sin "": Gemini no lo admite)."""
    item = schema["properties"]["events"]["items"]
    new_item = {**item, "properties": {**item["properties"], "kind": {"type": "string", "enum": list(EVENT_KINDS)}},
                "required": [*item["required"], "kind"]}
    return {**schema, "properties": {"events": {**schema["properties"]["events"], "items": new_item}}}


def event_schema() -> dict[str, Any]:
    """Schema vigente: con ENGINE_V4 añade `kind`."""
    return with_kind(EVENT_SCHEMA) if config.ENGINE_V4 else EVENT_SCHEMA


def clean_kind(value: Any) -> str:
    """Tipo de evento válido; si falta o no es uno de EVENT_KINDS, "action"."""
    kind = str(value or "").strip().lower()
    return kind if kind in EVENT_KINDS else DEFAULT_EVENT_KIND


@dataclass(frozen=True)
class Event:
    """Algo visible en el instante `t` (s de vídeo). `scene_start`: cambio de lugar respecto al anterior."""

    t: float
    description: str
    on_screen_text: str = ""
    importance: int = 0
    place: str = ""
    people: tuple[str, ...] = ()
    scene_start: bool = False
    visible_expressions: tuple[str, ...] = ()  # expresiones/gestos claramente visibles (sin emociones inferidas)
    key: bool = False  # momento clave de la pasada de historia: gana los huecos a los eventos de ventana
    text_ca: str = ""  # momento clave: su frase ya en catalán (de la pasada de historia), si la hay
    kind: str = DEFAULT_EVENT_KIND  # v4: action, reaction, appearance, place, object, text o entrance (ver EVENT_KINDS)
    gemini_importance: int = -1  # importancia que dio Gemini antes de subir una entrada a >= 2 (-1: la misma)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "people": list(self.people),
                "visible_expressions": list(self.visible_expressions)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Event":
        return cls(float(d["t"]), d["description"], d.get("on_screen_text", ""), int(d.get("importance", 0)),
                   d.get("place", ""), tuple(d.get("people", ())), bool(d.get("scene_start", False)),
                   tuple(d.get("visible_expressions", ())), bool(d.get("key", False)), d.get("text_ca", ""),
                   clean_kind(d.get("kind")), int(d.get("gemini_importance", -1)))


def build_events_prompt(window: tuple[float, float], dialogue: str = "") -> str:
    """Prompt en inglés: lista de eventos con hora en lugar de una descripción única."""
    lines = base_rules()
    lines.append(
        f"The image is a time-ordered grid (left to right, top to bottom, each tile labelled with its"
        f" time m:ss) of the video from {format_time(window[0])} to {format_time(window[1])}."
        f" List the distinct visual events in that window that a blind viewer needs, at most"
        f" {EVENTS_PER_WINDOW}, in time order. Each event: \"t\" = seconds from the start of the video"
        " when it happens (read it from the tile times), \"description\" = one short factual sentence"
        " in English, present tense, never just \"someone talks\"; \"on_screen_text\" as described above;"
        " \"importance\" 0-3 (0 = irrelevant detail, 1 = ambient, 2 = helps follow the video,"
        " 3 = essential to understand it); \"place\" = short English phrase for where it takes place;"
        " \"people\" = short appearance labels (clothes, hair, age) of the people who matter, empty list"
        " if none. Prefer what changes, and report the RESULT of an action (how people look after a change,"
        " what is now in place, where they now are) rather than its start. Never identify anyone."
    )
    if config.ENGINE_V4:
        lines.append(KIND_RULE)
    if dialogue.strip():
        lines.append("Dialogue heard in this window, with times, for context only: do not describe people"
                     " talking and do not repeat what the dialogue says:\n" + dialogue.strip())
    lines.append('Answer as JSON: {"events": [...]}.')
    return "\n".join(lines)


def format_dialogue(lines: list[DialogueLine], start: float, end: float) -> str:
    """Líneas de diálogo de la ventana, una por línea: «[m:ss] texto»."""
    return "\n".join(f"[{format_time(ln.start)}] {ln.text}" for ln in lines_overlapping(lines, start, end))


def _clean_event(raw: Any, window: tuple[float, float], offset: float = 0.0) -> Event | None:
    """Evento válido o None (campos que faltan, `t` fuera de la ventana, descripción vacía)."""
    if not isinstance(raw, dict):
        return None
    try:
        t = float(raw["t"]) + offset
        description = " ".join(str(raw["description"]).split())
        importance = int(raw["importance"])
    except (KeyError, TypeError, ValueError):
        return None
    if not description or not (window[0] - WINDOW_MARGIN <= t <= window[1] + WINDOW_MARGIN):
        return None
    people = raw.get("people") or []
    expressions = raw.get("visible_expressions") or []
    kind = clean_kind(raw.get("kind"))
    given = min(max(importance, 0), MAX_IMPORTANCE)
    importance = max(given, 2) if kind == "entrance" else given  # una entrada nueva siempre ayuda a seguir
    return Event(round(min(max(t, window[0]), window[1]), 3), description,
                 _screen_text(raw.get("on_screen_text")),
                 importance, " ".join(str(raw.get("place") or "").split()),
                 tuple(" ".join(str(p).split()) for p in people if str(p).strip()),
                 visible_expressions=tuple(" ".join(str(x).split()) for x in expressions if str(x).strip()),
                 kind=kind, gemini_importance=given if given != importance else -1)


def _screen_text(value: Any) -> str:
    """Texto en pantalla limpio; vacío si es un rótulo de cadena o marca de agua."""
    text = clean_on_screen_text(str(value or ""))
    return "" if is_ignored_text(text) else text


def parse_events(raw: str, window: tuple[float, float], limit: int = EVENTS_PER_WINDOW,
                 offset: float = 0.0) -> list[Event]:
    """JSON de Gemini -> eventos ordenados por `t`; ValueError si no es JSON con la forma esperada.

    `offset` se suma a cada `t` (tiempos relativos al clip -> absolutos).

    Si hay más de `limit`, se quedan los más importantes (a igualdad, los más recientes).
    """
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"Respuesta de eventos no válida: {raw[:300]!r}") from exc
    items = data.get("events") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError(f"Respuesta de eventos sin lista: {raw[:300]!r}")
    events = [e for e in (_clean_event(i, window, offset) for i in items) if e is not None]
    best = sorted(events, key=lambda e: (e.importance, e.t), reverse=True)[:limit]
    return sorted(best, key=lambda e: e.t)


def events_grid(video: Path, window: tuple[float, float], mids: tuple[float, ...], out_dir: Path) -> Path:
    """Graella de la ventana (en caché): medios de plano más relleno uniforme hasta EVENT_GRID_FRAMES."""
    out_dir.mkdir(parents=True, exist_ok=True)
    grid = out_dir / f"{video.stem}_events_{window[0]:08.3f}_{window[1]:08.3f}.jpg"
    if not grid.exists():
        build_grid(video, pick_times(window[0], window[1], mids, EVENT_GRID_FRAMES), grid, EVENT_GRID_COLUMNS)
    return grid


def describe_events(video: Path, window: tuple[float, float], mids: tuple[float, ...], dialogue: str,
                    frames_dir: Path) -> list[Event]:
    """Eventos de la ventana con Gemini: el vídeo (VISION_INPUT="video") o, si no, la graella."""
    if config.VISION_INPUT == "video":
        from .events_video import ClipTooLarge, describe_events_video
        try:
            return describe_events_video(Path(video), window, dialogue, frames_dir)
        except ClipTooLarge as exc:
            log.info("ventana %.1f-%.1f s: %s; se usa la graella", *window, exc)
    grid = events_grid(Path(video), window, mids, frames_dir)
    raw = describe_images([grid], build_events_prompt(window, dialogue), response_schema=event_schema())
    return parse_events(raw, window)
