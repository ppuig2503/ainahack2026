"""Descripción visual de huecos con Gemini (T10).

Extrae fotogramas de un hueco (y del plano anterior) con ffmpeg y pide a
Gemini una descripción objetiva y breve más el texto en pantalla.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel

from ..clients.gemini import describe_images
from ..config import EVENTS_IGNORED_TEXTS, MIN_ON_SCREEN_LETTERS, OPENING_FRAME_WINDOW_SECONDS, settings
from .card import ACTIVE
from .gaps import Gap
from .lookback import build_grid, format_time, pick_times

MAX_FRAME_WIDTH = 768
FFMPEG_TIMEOUT_SECONDS = 60
GAP_FRAME_FRACTIONS = (1 / 3, 2 / 3)

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "on_screen_text": {"type": "string"},
        "place": {"type": "string"},
        "people": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["description", "on_screen_text", "place", "people"],
}


class VisionResult(BaseModel):
    description: str
    on_screen_text: str = ""
    place: str = ""  # lugar en inglés, frase corta
    people: list[str] = []  # etiquetas de aspecto de las personas relevantes del fotograma actual
    opening_ca: str = ""  # apertura ya en catalán que da la pasada de historia (camino simple), si la hay
    opening_draft: str = ""  # apertura determinista en catalán (de la ambientación de la historia), si la hay


def _opening_frame_times(gap: Gap) -> list[float]:
    """Fotogramas del primer plano (no del span, que puede ser minúsculo)."""
    window = min(gap.shot.end - gap.shot.start, OPENING_FRAME_WINDOW_SECONDS)
    return [gap.shot.start + window * f for f in GAP_FRAME_FRACTIONS]


def _frame_times(gap: Gap) -> list[float]:
    """Instantes a extraer: 1/3 y 2/3 del hueco y, si existe, medio del plano previo."""
    if gap.opening:
        return _opening_frame_times(gap)
    duration = gap.end - gap.start
    times = [gap.start + duration * f for f in GAP_FRAME_FRACTIONS]
    if gap.prev_shot is not None:
        times.append((gap.prev_shot.start + gap.prev_shot.end) / 2)
    return times


def _extract_one(video: Path, t: float, out: Path) -> None:
    """Un fotograma JPEG en el instante `t`, escalado a ancho máximo 768."""
    cmd = [
        "ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
        "-frames:v", "1", "-vf", f"scale='min({MAX_FRAME_WIDTH},iw)':-2",
        "-q:v", "3", str(out), "-y",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg no está instalado o no está en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg tardó demasiado extrayendo t={t:.2f}s") from exc
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"ffmpeg falló en t={t:.2f}s: {proc.stderr.strip()[:300]}")


def _lookback_frames(video: Path, gap: Gap, out_dir: Path) -> list[Path]:
    """[graella de lo ocurrido desde `look_from`, fotograma grande del medio del hueco]."""
    grid = out_dir / f"{video.stem}_grid_{gap.look_from:08.3f}_{gap.end:08.3f}.jpg"
    if not grid.exists():
        build_grid(video, pick_times(gap.look_from, gap.end, gap.look_mids), grid)
    now = out_dir / f"{video.stem}_{(gap.start + gap.end) / 2:08.3f}s.jpg"
    if not now.exists():
        _extract_one(video, (gap.start + gap.end) / 2, now)
    return [grid, now]


def extract_frames(video: Path, gap: Gap, out_dir: Path | None = None) -> list[Path]:
    """Extrae los fotogramas del hueco; el último es del plano previo si hay."""
    video = Path(video)
    if not video.is_file():
        raise FileNotFoundError(f"Vídeo no encontrado: {video}")
    out_dir = out_dir or settings.cache_dir / video.stem / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    if gap.look_from is not None:
        return _lookback_frames(video, gap, out_dir)
    paths = []
    for t in _frame_times(gap):
        out = out_dir / f"{video.stem}_{t:08.3f}s.jpg"
        _extract_one(video, t, out)
        paths.append(out)
    return paths


# Principios generales de audiodescripción profesional (UNE 153020); sin ejemplos de ningún vídeo concreto.
AD_PRINCIPLES = (
    "Audio-description principles: describe what a blind viewer needs to follow the plot, not everything"
    " that is visible; when the picture contradicts or completes what the dialogue says, the picture is the"
    " point; describe the RESULT of an action (how someone looks or what is now in place) rather than its"
    " start; say who, where and when at the start and at every scene change; describe only expressions and"
    " gestures that are visible, never inferred feelings."
)


NAME_RULE = ("Name a listed character ONLY when they clearly match the listed appearance; otherwise describe"
             " them with a DISTINCTIVE description (clothes, hair, colours, what they carry), never just"
             ' "a man", "a woman", "a person" or "someone". Never name anyone not in the list.')
PEOPLE_RULE = ("Never identify people by their face; refer to each person with a DISTINCTIVE description"
               " (clothes, hair, colours, what they carry), never just \"a man\", \"a woman\", \"a person\""
               " or \"someone\"; if the person is in the people list (when given), use that exact label or name.")


def base_rules(sheet_hint: str = "") -> list[str]:
    """Reglas comunes de los prompts de visión (también las usa el de eventos)."""
    rules = _plain_rules()
    hint = (sheet_hint or ACTIVE.get().hint).strip()
    if hint:  # con ficha: se puede nombrar a los personajes listados
        rules[4] = NAME_RULE
        rules.append(hint)
    people = ACTIVE.get().people.strip()
    if people:
        rules.append(people)
    return rules


def _plain_rules() -> list[str]:
    return [
        "You are an audio-description assistant for blind and low-vision viewers.",
        AD_PRINCIPLES,
        "Describe objectively and briefly (1-2 sentences) what is visible"
        " and what changed, in present tense.",
        "Do not interpret emotions or intentions and do not anticipate what happens next.",
        PEOPLE_RULE,
        "Copy into on_screen_text ONLY prominent text meant to be read by the"
        " viewer (title cards, credits, captions, large signs or screens that"
        " are the focus of the shot), verbatim and only complete, fully legible"
        " words; ignore background writing (boards, posters, labels,"
        " clothing) and partially visible or cut-off words; empty string if none.",
    ]


def build_prompt(has_prev_shot: bool, context: str = "", sheet_hint: str = "", opening: bool = False,
                 look_window: tuple[float, float] | None = None) -> str:
    """Prompt en inglés para Gemini."""
    lines = base_rules(sheet_hint)
    if opening:
        lines.append(
            "These images are the very beginning of the video. Give an establishing"
            " description that LEADS with the PLACE (where we are, and the time of day if"
            " visible), e.g. \"A busy market square.\", and only then says who is there"
            " (people by appearance only, never identified) and any prominent title text."
        )
    if look_window is not None:
        lines.append(_lookback_instructions(*look_window))
    elif has_prev_shot:
        lines.append(
            "The last image is the previous shot: use it only to know what is new. Describe only the current shot (the other images); never describe the previous shot."
        )
    if context.strip():
        lines.append(
            "Dialogue heard during this window, for context only: do not describe people"
            " talking and do not repeat what the dialogue says:\n" + context.strip()
        )
    lines.append(
        'Also fill "place": a short English phrase for where the current shot takes place'
        ' (e.g. "city street at night", "small kitchen"), and "people": a list of'
        ' short appearance labels (clothes, hair, age) of the people who matter in the current'
        ' (now) frame, e.g. "bald man in grey shirt"; empty list if none. Never identify anyone.'
    )
    lines.append('Answer as JSON with the keys "description", "on_screen_text", "place" and "people".')
    return "\n".join(lines)


def _lookback_instructions(t1: float, t2: float) -> str:
    return (
        f"Image 1 is a time-ordered grid (left to right, top to bottom, each tile labelled"
        f" with its time m:ss) of what happened from {format_time(t1)} to {format_time(t2)};"
        " people may be talking during it. Image 2 is what is on screen now."
        " Report the single most important visual event or change in that window that a"
        " blind viewer needs (actions and their result, objects handled, a"
        ' change of place), never just "someone talks". Prefer what changed over what'
        " merely remains on screen, and the result of an action over its start."
    )


def clean_on_screen_text(text: str) -> str:
    """Colapsa espacios; vacío si tiene menos de MIN_ON_SCREEN_LETTERS letras."""
    collapsed = " ".join((text or "").split())
    if sum(c.isalpha() for c in collapsed) < MIN_ON_SCREEN_LETTERS:
        return ""
    return collapsed


def is_ignored_text(text: str) -> bool:
    """¿Es un logo de cadena o marca de agua (lista EVENTS_IGNORED_TEXTS)?"""
    return "".join(c for c in text.lower() if c.isalnum()) in EVENTS_IGNORED_TEXTS


def describe(gap: Gap, frames: list[Path], context: str = "", sheet_hint: str = "") -> VisionResult:
    """Describe el hueco con Gemini (modelo de `settings.gemini_model`)."""
    window = None if gap.look_from is None else (gap.look_from, gap.end)
    prompt = build_prompt(gap.prev_shot is not None, context, sheet_hint, gap.opening, window)
    raw = describe_images(frames, prompt, response_schema=RESPONSE_SCHEMA)
    try:
        result = VisionResult.model_validate_json(raw)
    except ValueError as exc:  # pydantic ValidationError hereda de ValueError
        raise ValueError(f"Respuesta de Gemini no válida: {raw[:300]!r}") from exc
    return result.model_copy(
        update={"on_screen_text": clean_on_screen_text(result.on_screen_text),
                "place": " ".join(result.place.split()),
                "people": [" ".join(p.split()) for p in result.people if p.strip()]}
    )
