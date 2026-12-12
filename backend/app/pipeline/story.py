"""Pasada de historia: qué debe VER (no oír) una persona ciega para entender el vídeo.

Una llamada a Gemini con el vídeo entero (si dura <= STORY_MAX_SECONDS) o, si es más largo, una por
bloque de ~STORY_BLOCK_SECONDS pasando el resumen del bloque anterior. El clip va a 360p y sin audio,
más la transcripción con tiempos de todo el habla del tramo. Respuesta en JSON estricto:
{summary, setting: {place, time, people, at_start}, key_moments: [{t, description, why_it_matters}]}.

Cada bloque se guarda en <vídeo>/story/<inicio>_<fin>.json y se comparte entre trozos del streaming
(`get_story` es perezosa y atómica por vídeo). Los momentos clave pasan al planificador como eventos
de importancia máxima con `key=True`; `setting` alimenta la apertura. Nada de esto lee ficheros de
docs/gold: las respuestas de referencia solo sirven para puntuar (scripts/score.py).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .. import config
from ..config import (CAST_MAX, STORY_MATCH_SECONDS, STORY_RUNS, KEY_DEDUPE_SECONDS, KEY_MERGE_SECONDS, KEY_OPENING_SECONDS, STORY_BLOCK_SECONDS, STORY_KEY_IMPORTANCE,
                      STORY_KEY_MOMENTS_MAX, STORY_MAX_SECONDS, STORY_VIDEO_MAX_MB)
from .card import ACTIVE
from .dialogue import DialogueLine, dialogue_regions, regions_in_windows, transcribe_cached
from .events import Event, format_dialogue
from .lookback import format_time
from .vision import AD_PRINCIPLES

log = logging.getLogger("descriu.pipeline")

STORY_VERSION = 6
STORY_VERSION_V4 = 7  # ENGINE_V4: regla de estilo de "text_ca" (frase simple, acción, lugar solo si cambia)
V4_TEXT_CA_RULE = ("Write each \"text_ca\" as one simple Catalan subject-verb-object sentence in present tense,"
                   " focused on the visible action or reaction; mention the place only when the scene changes.")


def story_version() -> int:
    return STORY_VERSION_V4 if config.ENGINE_V4 else STORY_VERSION
KINDS = ("start", "result", "state")
DEFAULT_KIND = "state"
MARGIN = 1.0  # s; tolerancia al validar que `t` cae dentro del bloque
Block = tuple[float, float]

STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "cast": {"type": "array", "items": {"type": "string"}},
        "names": {"type": "array", "items": {
            "type": "object",
            "properties": {"label": {"type": "string"}, "name": {"type": "string"},
                           "gender": {"type": "string", "enum": ["m", "f", "unknown"]}},
            "required": ["label", "name", "gender"],
        }},
        "setting": {"type": "object", "properties": {
            "place": {"type": "string"},
            "time_of_day": {"type": "string"},
            "people_count": {"type": "integer"},
            "people": {"type": "array", "items": {"type": "string"}},
            "story_elements_at_start": {"type": "array", "items": {"type": "string"}},
            "opening_ca": {"type": "string"},
        }, "required": ["place", "time_of_day", "people_count", "people", "story_elements_at_start", "opening_ca"]},
        "key_moments": {"type": "array", "items": {
            "type": "object",
            "properties": {"t": {"type": "number"}, "description": {"type": "string"},
                           "text_ca": {"type": "string"},
                           "why_it_matters": {"type": "string"},
                           "kind": {"type": "string", "enum": list(KINDS)}},
            "required": ["t", "description", "text_ca", "why_it_matters", "kind"],
        }},
    },
    "required": ["summary", "cast", "names", "setting", "key_moments"],
}


@dataclass(frozen=True)
class KeyMoment:
    t: float
    description: str
    why_it_matters: str = ""
    kind: str = DEFAULT_KIND  # "start" (empieza una acción), "result" (su resultado) o "state" (un estado visible)
    text_ca: str = ""  # la frase ya en catalán (camino simple); vacío: ALIA traduce la descripción


@dataclass(frozen=True)
class Setting:
    place: str = ""
    time_of_day: str = ""
    people: tuple[str, ...] = ()  # etiquetas de aspecto estables (en catalán) de las personas del principio
    elements: tuple[str, ...] = ()  # lo visible al empezar que importa para la historia (sin avanzar nada)
    people_count: int = 0
    opening_ca: str = ""  # la apertura ya en catalán (camino simple); vacío: apertura determinista


@dataclass(frozen=True)
class StoryBlock:
    start: float
    end: float
    summary: str
    setting: Setting = field(default_factory=Setting)
    moments: tuple[KeyMoment, ...] = ()
    cast: tuple[str, ...] = ()  # etiquetas estables (catalán) de las personas que importan en el bloque
    names: tuple[tuple[str, str, str], ...] = ()  # (etiqueta del reparto, nombre, género "m"/"f"/"unknown") seguros

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start, "end": self.end, "summary": self.summary, "setting": asdict(self.setting),
                "moments": [asdict(m) for m in self.moments], "cast": list(self.cast),
                "names": [list(n) for n in self.names]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "StoryBlock":
        s = d.get("setting") or {}
        setting = Setting(s.get("place", ""), s.get("time_of_day", ""), tuple(s.get("people", ())),
                          tuple(s.get("elements", ())), int(s.get("people_count", 0)), s.get("opening_ca", ""))
        moments = tuple(KeyMoment(float(m["t"]), m["description"], m.get("why_it_matters", ""), m.get("kind", DEFAULT_KIND), m.get("text_ca", ""))
                        for m in d.get("moments", ()))
        names = tuple((str(n[0]), str(n[1]), str(n[2]) if len(n) > 2 else "unknown") for n in d.get("names", ())
                      if isinstance(n, (list, tuple)) and len(n) >= 2)
        return cls(float(d["start"]), float(d["end"]), d["summary"], setting, moments, tuple(d.get("cast", ())),
                   names)


@dataclass(frozen=True)
class Story:
    """Bloques de historia ya calculados (en orden) que cubren, como mínimo, el tramo pedido."""

    blocks: tuple[StoryBlock, ...]

    @property
    def summary(self) -> str:
        return " ".join(b.summary for b in self.blocks if b.summary)

    @property
    def cast(self) -> list[str]:
        """Reparto global: etiquetas de todos los bloques sin repetir, como mucho CAST_MAX."""
        return merge_cast_labels([c for b in self.blocks for c in b.cast])

    @property
    def names(self) -> list[tuple[str, str, str]]:
        """Nombres seguros de todos los bloques: sin repetir y sin los que chocan (un nombre con dos
        etiquetas o una etiqueta con dos nombres se descartan)."""
        return merge_block_names([list(b.names) for b in self.blocks])

    @property
    def setting(self) -> Setting | None:
        """Ambientación del principio del vídeo (solo si el primer bloque empieza en 0)."""
        return self.blocks[0].setting if self.blocks and self.blocks[0].start <= 0 else None

    def key_events(self, span: Block) -> list[Event]:
        """Momentos clave de `span` como eventos de importancia máxima; los de la apertura se omiten."""
        return [Event(m.t, m.description, importance=STORY_KEY_IMPORTANCE, key=True, text_ca=m.text_ca)
                for b in self.blocks for m in b.moments
                if span[0] <= m.t < span[1] and m.t >= KEY_OPENING_SECONDS]


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def drop_conflicting_names(names: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Quita duplicados exactos y TODAS las entradas implicadas en un conflicto (una etiqueta con dos nombres
    o un nombre con dos etiquetas)."""
    unique: dict[tuple[str, str], tuple[str, str, str]] = {}
    for label, name, gender in names:
        unique.setdefault((_fold(label), _fold(name)), (label, name, gender))
    by_label: dict[str, set[str]] = {}
    by_name: dict[str, set[str]] = {}
    for label, name in unique:
        by_label.setdefault(label, set()).add(name)
        by_name.setdefault(name, set()).add(label)
    return [v for (label, name), v in unique.items() if len(by_label[label]) == 1 and len(by_name[name]) == 1]


def merge_block_names(blocks: list[list[tuple[str, str, str]]]) -> list[tuple[str, str, str]]:
    """Nombres de varios bloques (cada uno ya sin conflictos). Entre bloques la etiqueta de una persona puede
    cambiar: un mismo nombre con varias etiquetas se conserva (todas apuntan a él); solo se quita una etiqueta
    que en dos bloques lleva nombres distintos."""
    out: dict[str, tuple[str, str, str]] = {}
    bad: set[str] = set()
    for names in blocks:
        for label, name, gender in names:
            key = _fold(label)
            if key in out and _fold(out[key][1]) != _fold(name):
                bad.add(key)
            out.setdefault(key, (label, name, gender))
    return [v for k, v in out.items() if k not in bad]


def _clean_names(values: Any, cast: tuple[str, ...]) -> tuple[tuple[str, str, str], ...]:
    """Nombres del JSON: solo etiquetas que están en el reparto (con su grafía), sin nombres vacíos ni conflictos."""
    spelling = {_fold(c): c for c in cast}
    found: list[tuple[str, str, str]] = []
    for raw in values if isinstance(values, list) else []:
        if not isinstance(raw, dict):
            continue
        label, name = spelling.get(_fold(_text(raw.get("label")))), _text(raw.get("name"))
        gender = _text(raw.get("gender")).lower()
        if label and name:
            found.append((label, name, gender if gender in ("m", "f") else "unknown"))
    return tuple(drop_conflicting_names(found))


def merge_cast_labels(labels: list[str]) -> list[str]:
    """Etiquetas sin repetir (sin distinguir mayúsculas), en orden y como mucho CAST_MAX."""
    seen: dict[str, str] = {}
    for label in labels:
        seen.setdefault(" ".join(label.casefold().split()), label)
    return list(seen.values())[:CAST_MAX]


def dedupe_against_key(events: list[Event], key: list[Event], seconds: float = KEY_DEDUPE_SECONDS) -> list[Event]:
    """Quita los eventos de ventana a menos de `seconds` de un momento clave (no se dice dos veces)."""
    return [e for e in events if all(abs(e.t - k.t) > seconds for k in key)]


def split_blocks(duration: float, progressive: bool = False) -> list[Block]:
    """Un solo bloque si cabe en STORY_MAX_SECONDS; si no, bloques iguales de ~STORY_BLOCK_SECONDS.

    `progressive` (streaming): el límite de un solo bloque baja a STORY_BLOCK_SECONDS, para que el
    primer trozo no espere a la historia de todo el vídeo.
    """
    if duration <= (STORY_BLOCK_SECONDS if progressive else STORY_MAX_SECONDS):
        return [(0.0, round(duration, 3))]
    n = max(1, math.ceil(duration / STORY_BLOCK_SECONDS - 0.25))
    step = duration / n
    return [(round(k * step, 3), round((k + 1) * step, 3)) for k in range(n)]


def blocks_needed(duration: float, span: Block, progressive: bool = False) -> list[Block]:
    """Bloques que hay que tener para cubrir `span` (los anteriores van incluidos: pasan su resumen)."""
    blocks = split_blocks(duration, progressive)
    last = max((i for i, b in enumerate(blocks) if b[0] < span[1] - 1e-6), default=0)
    return blocks[:last + 1]


def build_story_prompt(block: Block, dialogue: str = "", prev_summary: str = "",
                       prev_cast: tuple[str, ...] | list[str] = ()) -> str:
    """Prompt en inglés: la pregunta del ciego, principios generales y JSON estricto."""
    lines = [
        "You are an audio-description consultant for blind and low-vision viewers.",
        AD_PRINCIPLES,
        f"The video is a silent {block[1] - block[0]:.0f}-second clip (no audio) of the original video from"
        f" {format_time(block[0])} to {format_time(block[1])}.",
        "Question: what must a blind viewer SEE (not hear) to understand this story?",
    ]
    hint = ACTIVE.get().hint.strip()
    if hint:
        lines.append(hint + "\nUse these names (in CATALAN, with their personal article) in \"text_ca\" and"
                     " \"opening_ca\" ONLY for a character that clearly matches the listed appearance or is named in"
                     " the dialogue; otherwise describe the person visually. Never name anyone not in the list.")
    if prev_summary.strip():
        lines.append("Summary of the part of the video before this clip: " + prev_summary.strip())
    if prev_cast:
        lines.append("Cast already established (reuse these labels exactly for the same people): "
                     + "; ".join(prev_cast))
    if dialogue.strip():
        lines.append("Everything said in the clip (it has no sound), with absolute times m:ss:\n" + dialogue.strip())
    lines.append(
        "Answer as JSON with: \"summary\" = two sentences with the story of this clip; \"cast\" = the people"
        f" who matter in this clip (at most {CAST_MAX}), each with a stable short label IN CATALAN that identifies"
        " them for the whole video: article + noun + one or two distinguishing visible traits, at most 7 words,"
        " e.g. \"l'home alt amb jersei blau\" or \"la dona de les ulleres\"; labels of different people must differ"
        " already in their first words, labels never contain a name (names go in \"names\"), and each person always keeps the same label; \"setting\" ="
        " the situation at the very start, all text values in CATALAN: {\"place\" = where it takes place as a"
        " short noun phrase with its article, \"time_of_day\" = e.g. \"de dia\" or \"de nit\" if visible else"
        " empty, \"people_count\" = how many people are visible at the start, \"people\" = the stable short"
        " appearance labels of those people, copied EXACTLY from \"cast\", \"story_elements_at_start\" ="
        " short noun phrases for the visible things at the very start that matter to follow the story (objects,"
        " decoration, how things are laid out), WITHOUT revealing anything that happens later, \"opening_ca\" ="
        " the opening a blind viewer hears first, in CATALAN, at most 20 words, as one or two short sentences:"
        " the place, how many people there are and how they look, and the story-relevant things visible at the"
        " start, with NO spoilers; COUNT the people carefully across the first seconds of the clip (people who"
        " walk in or are partly hidden count too) before writing the number}; \"key_moments\" ="
        " between 3 and"
        f" {STORY_KEY_MOMENTS_MAX} items in time order, each {{\"t\" = seconds FROM THE START OF THE CLIP"
        " when the moment is visible, \"description\" = one factual sentence in English, present tense,"
        " describing the RESULT that can be seen, \"text_ca\" = the same moment as the sentence a blind viewer"
        " will hear, IN CATALAN, at most 15 words, present tense, focused on the visible result, with concrete"
        " clothing, objects and colours, no emotions or intentions, and no person's name unless it is said in the"
        " dialogue and it is clear who it is, \"why_it_matters\" = why a blind viewer needs it, \"kind\" ="
        " \"result\" if it is the outcome of an action or a change, \"state\" if it is something visible that"
        " holds, \"start\" only if it merely begins an action}. Key moments must be OUTCOMES and state changes"
        " a viewer needs, never the mere start of an action (not \"they go into the rooms\" but how they look"
        " when they come out). If an action and its result both matter, give ONE moment, placed at the result."
        " \"names\" = ONLY the people of \"cast\" whose name is CERTAIN: someone addresses them by name or they"
        " introduce themselves in the dialogue and it is unambiguous which visible person it is, or they match a"
        " Known character of the context; each {\"label\" = copied EXACTLY from \"cast\", \"name\" = the name in"
        " its usual Catalan written form without article, \"gender\" = \"m\", \"f\" or \"unknown\"}; leave out"
        " anyone uncertain (empty list if none). In \"text_ca\" and \"opening_ca\" refer to each person who acts by"
        " their name from \"names\" (with its Catalan personal article en/la/l') or else by their EXACT \"cast\""
        " label; never by a generic «un home», «una dona», «una persona», «un noi»,"
        " «una noia» or «algú». When a new person appears in a key moment, say how they appear (enters"
        " through the door, appears next to someone...)."
        " Choose the visual moments that carry the story, especially where the picture completes or"
        " contradicts the dialogue, and leave out what the dialogue already makes clear. Never identify anyone.")
    if config.ENGINE_V4:
        lines.append(V4_TEXT_CA_RULE)
    return "\n".join(lines)


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _texts(values: Any) -> tuple[str, ...]:
    return tuple(t for t in (_text(v) for v in (values if isinstance(values, list) else [])) if t)


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _clean_moment(raw: Any, duration: float, offset: float) -> KeyMoment | None:
    if not isinstance(raw, dict):
        return None
    try:
        t, description = float(raw["t"]), _text(raw["description"])
    except (KeyError, TypeError, ValueError):
        return None
    if not description or not (-MARGIN <= t <= duration + MARGIN):
        return None
    kind = _text(raw.get("kind")).lower()
    return KeyMoment(round(min(max(t, 0.0), duration) + offset, 3), description, _text(raw.get("why_it_matters")),
                     kind if kind in KINDS else DEFAULT_KIND, _text(raw.get("text_ca")))


def merge_starts(moments: list[KeyMoment]) -> list[KeyMoment]:
    """Resultado antes que inicio: un `start` seguido de otro momento a <= KEY_MERGE_SECONDS se funde en él
    (se queda el posterior, con su descripción del resultado); un `start` suelto solo se conserva si no hay
    ningún `result` en el bloque."""
    ordered = sorted(moments, key=lambda m: m.t)
    has_result = any(m.kind == "result" for m in ordered)
    kept = []
    for i, m in enumerate(ordered):
        if m.kind == "start" and (has_result or any(0 < n.t - m.t <= KEY_MERGE_SECONDS for n in ordered[i + 1:])):
            continue
        kept.append(m)
    return kept


def parse_story(raw: str, block: Block) -> StoryBlock:
    """JSON de Gemini -> bloque de historia (tiempos relativos al clip pasan a absolutos); ValueError si no vale."""
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"Respuesta de historia no válida: {raw[:300]!r}") from exc
    if not isinstance(data, dict) or not _text(data.get("summary")):
        raise ValueError(f"Respuesta de historia sin resumen: {raw[:300]!r}")
    s = data.get("setting") if isinstance(data.get("setting"), dict) else {}
    setting = Setting(_text(s.get("place")), _text(s.get("time_of_day")),
                      _texts(s.get("people")), _texts(s.get("story_elements_at_start")), _count(s.get("people_count")),
                      _text(s.get("opening_ca")))
    items = data.get("key_moments") if isinstance(data.get("key_moments"), list) else []
    moments = [m for m in (_clean_moment(i, block[1] - block[0], block[0]) for i in items) if m is not None]
    cast = tuple(merge_cast_labels(list(_texts(data.get("cast")))))
    return StoryBlock(block[0], block[1], _text(data["summary"]), setting,
                      tuple(merge_starts(moments)[:STORY_KEY_MOMENTS_MAX]), cast,
                      _clean_names(data.get("names"), cast))


def _match(m: KeyMoment, others: list[KeyMoment]) -> KeyMoment | None:
    """Momento de otra llamada a menos de STORY_MATCH_SECONDS (el más cercano)."""
    near = [o for o in others if abs(o.t - m.t) <= STORY_MATCH_SECONDS]
    return min(near, key=lambda o: abs(o.t - m.t), default=None)


def consensus(runs: list[StoryBlock]) -> StoryBlock:
    """Un bloque a partir de varias llamadas: solo los momentos clave que salen en todas (tiempo medio, `result`
    gana a lo demás). Con una sola llamada válida, esa tal cual (unión si otra falló); si no coincide
    ninguno, los de la primera. Resumen, ambientación y reparto, de la primera."""
    first, rest = runs[0], runs[1:]
    if not rest:
        return first
    agreed = []
    for m in first.moments:
        others = [_match(m, list(r.moments)) for r in rest]
        if all(others):
            group = [m, *others]
            kind = "result" if any(x.kind == "result" for x in group) else m.kind
            agreed.append(dataclasses.replace(m, t=round(sum(x.t for x in group) / len(group), 3), kind=kind,
                                              text_ca=m.text_ca))  # la frase, la de la primera llamada
    moments = merge_starts(agreed or list(first.moments))[:STORY_KEY_MOMENTS_MAX]
    # un nombre solo se conserva si todas las demás llamadas dan el mismo nombre (a cualquier etiqueta)
    names = tuple(n for n in first.names if all(any(_fold(n[1]) == _fold(o[1]) for o in r.names) for r in rest))
    return dataclasses.replace(first, moments=tuple(moments), names=names)


def _one_run(clip: bytes, block: Block, prompt: str) -> StoryBlock:
    from ..clients.gemini import describe_video

    return parse_story(describe_video(clip, prompt, response_schema=STORY_SCHEMA, hedge_seconds=0), block)


def describe_story(video: Path, block: Block, dialogue: str, prev_summary: str, work_dir: Path,
                   prev_cast: tuple[str, ...] = ()) -> StoryBlock:
    """Paso real: clip 360p sin audio del bloque + transcripción a Gemini, STORY_RUNS veces en paralelo
    (autoconsistencia: ver `consensus`). Si falla alguna, se sigue con las que han ido bien."""
    from .events_video import window_clip

    clip = window_clip(Path(video), block, work_dir / "clips", max_mb=STORY_VIDEO_MAX_MB).read_bytes()
    prompt = build_story_prompt(block, dialogue, prev_summary, prev_cast)
    runs = max(1, STORY_RUNS)
    with ThreadPoolExecutor(max_workers=runs) as pool:
        futures = [pool.submit(_one_run, clip, block, prompt) for _ in range(runs)]
    done, errors = [], []
    for f in futures:
        try:
            done.append(f.result())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    if not done:
        raise errors[0]
    if errors:
        log.warning("story: %d de %d llamadas fallaron (%s); se sigue con las demás", len(errors), runs, errors[0])
    return consensus(done)


# --- caché y carga perezosa ----------------------------------------------------------------

def _path(out_dir: Path, block: Block) -> Path:
    return out_dir / "story" / f"{block[0]:.2f}_{block[1]:.2f}.json"


def load_block(out_dir: Path, block: Block) -> StoryBlock | None:
    try:
        data = json.loads(_path(out_dir, block).read_text())
        if data.get("version") != story_version() or data.get("card", "") != ACTIVE.get().digest:
            return None
        return StoryBlock.from_dict(data["block"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_block(out_dir: Path, block: StoryBlock) -> None:
    path = _path(out_dir, (block.start, block.end))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": story_version(), "card": ACTIVE.get().digest, "block": block.to_dict()}, ensure_ascii=False, indent=2))
    tmp.replace(path)


async def _block_dialogue(ing: Any, steps: Any, speech: list[Block] | None, block: Block, out_dir: Path,
                          sem: asyncio.Semaphore) -> str:
    """Transcripción con tiempos de todo el habla del bloque (Whisper por tramo, con caché)."""
    if not speech or steps.transcribe_region is None:
        return ""
    todo = regions_in_windows(dialogue_regions(speech), [block])

    async def one(region: Block) -> DialogueLine | None:
        async with sem:
            return await asyncio.to_thread(transcribe_cached, steps.transcribe_region, ing.audio_path, out_dir, region)

    lines = [ln for ln in await asyncio.gather(*(one(r) for r in todo)) if ln]
    return format_dialogue(lines, *block)


_locks: dict[tuple[int, str, float], asyncio.Lock] = {}
_prefetch: dict[tuple[int, str], asyncio.Task] = {}


def _lock(video_id: str, block: Block) -> asyncio.Lock:
    # Un candado por vídeo, bloque y bucle de eventos (los tests crean varios bucles): el trozo 0
    # solo espera al bloque 0 aunque el precálculo esté calculando uno posterior.
    return _locks.setdefault((id(asyncio.get_running_loop()), video_id, block[0]), asyncio.Lock())


async def _compute_blocks(ing: Any, steps: Any, speech: list[Block] | None, blocks: list[Block], out_dir: Path,
                          sem: asyncio.Semaphore) -> list[StoryBlock] | None:
    """Bloques en orden (cada uno recibe el resumen y el reparto de los anteriores); None si alguno falla."""
    from .orchestrator import _call

    done: list[StoryBlock] = []
    for block in blocks:
        async with _lock(ing.video_id, block):
            cached = load_block(out_dir, block)
            if cached is None:
                try:
                    dialogue = await _block_dialogue(ing, steps, speech, block, out_dir, sem)
                    prev = done[-1].summary if done else ""
                    extra = (tuple(Story(tuple(done)).cast),) if done and Story(tuple(done)).cast else ()
                    async with sem:
                        cached = await _call("story", steps.story, ing.video_path, block, dialogue, prev, out_dir,
                                             *extra)
                except Exception as exc:  # noqa: BLE001
                    log.warning("story falló en el bloque %.1f-%.1f s: %s; se sigue sin historia", *block, exc)
                    return None
                save_block(out_dir, cached)
                log.info("story %.1f-%.1f s: %s | %d momentos clave", *block, cached.summary, len(cached.moments))
        done.append(cached)
    return done


def _start_prefetch(ing: Any, steps: Any, speech: list[Block] | None, out_dir: Path, sem: asyncio.Semaphore) -> None:
    """Calcula en segundo plano los bloques posteriores (una sola vez por vídeo), para que los
    trozos siguientes ya los tengan."""
    key = (id(asyncio.get_running_loop()), ing.video_id)
    if key in _prefetch and not _prefetch[key].done():
        return
    _prefetch[key] = asyncio.create_task(
        _compute_blocks(ing, steps, speech, split_blocks(ing.duration, True), out_dir, sem))


async def get_story(ing: Any, steps: Any, speech: list[Block] | None, span: Block, out_dir: Path,
                    sem: asyncio.Semaphore, progressive: bool = False) -> Story | None:
    """Historia que cubre `span`: de la caché o calculada (una sola vez por bloque y vídeo).

    Un fallo se registra y devuelve None: el motor sigue sin historia, como antes.
    `progressive` (streaming): bloques de STORY_BLOCK_SECONDS; solo se espera a los que cubren `span` y
    el resto se calcula en segundo plano.
    """
    needed = blocks_needed(ing.duration, span, progressive)
    done = await _compute_blocks(ing, steps, speech, needed, out_dir, sem)
    if done is None:
        return None
    if progressive and len(needed) < len(split_blocks(ing.duration, True)):
        _start_prefetch(ing, steps, speech, out_dir, sem)
    return Story(tuple(done))
