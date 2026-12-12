"""Descripción visual de huecos con Gemini (T10).

Extrae fotogramas de un hueco (y del plano anterior) con ffmpeg y pide a
Gemini una descripción objetiva y breve más el texto en pantalla.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel

from ..clients.gemini import describe_images
from ..config import MIN_ON_SCREEN_LETTERS, settings
from .gaps import Gap

MAX_FRAME_WIDTH = 768
FFMPEG_TIMEOUT_SECONDS = 60
GAP_FRAME_FRACTIONS = (1 / 3, 2 / 3)

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "on_screen_text": {"type": "string"},
        "people": {"type": "array", "items": {
            "type": "object",
            "properties": {"label": {"type": "string"}, "label_ca": {"type": "string"}},
            "required": ["label", "label_ca"]}},
    },
    "required": ["description", "on_screen_text"],
}


class Person(BaseModel):
    """Persona sin nombre con etiqueta fija (inglés) y su forma catalana con artículo."""

    label: str
    label_ca: str = ""


class VisionResult(BaseModel):
    description: str
    on_screen_text: str = ""
    people: list[Person] = []


def _frame_times(gap: Gap) -> list[float]:
    """Instantes a extraer: 1/3 y 2/3 del hueco y, si existe, medio del plano previo."""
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


def extract_frames(video: Path, gap: Gap, out_dir: Path | None = None) -> list[Path]:
    """Extrae los fotogramas del hueco; el último es del plano previo si hay."""
    video = Path(video)
    if not video.is_file():
        raise FileNotFoundError(f"Vídeo no encontrado: {video}")
    out_dir = out_dir or settings.cache_dir / video.stem / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for t in _frame_times(gap):
        out = out_dir / f"{video.stem}_{t:08.3f}s.jpg"
        _extract_one(video, t, out)
        paths.append(out)
    return paths


def build_prompt(has_prev_shot: bool, context: str = "", sheet_hint: str = "",
                 known_people: tuple[str, ...] | list[str] = ()) -> str:
    """Prompt en inglés para Gemini."""
    lines = [
        "You are an audio-description assistant for blind and low-vision viewers.",
        "Describe objectively and briefly (1-2 sentences) what is visible"
        " and what changed, in present tense.",
        "Do not interpret emotions or intentions and do not anticipate what happens next.",
        "Never identify or name people by their face; use neutral descriptions"
        ' such as "a woman" or "a man with a hat".',
        "Copy into on_screen_text ONLY prominent text meant to be read by the"
        " viewer (title cards, credits, captions, large signs or screens that"
        " are the focus of the shot), verbatim and only complete, fully legible"
        " words; ignore background writing (chalkboards, posters, labels,"
        " clothing) and partially visible or cut-off words; empty string if none.",
    ]
    if sheet_hint.strip():
        # Con ficha: se puede nombrar a los personajes listados, solo si encajan con su aspecto.
        lines[3] = ("Name a listed character ONLY when they clearly match the listed appearance in these "
                    "frames; otherwise describe them visually "
                    'such as "a woman" or "a man with a hat". Never name anyone not in the list.')
        lines.append(sheet_hint.strip())
    if has_prev_shot:
        lines.append(
            "The last image is the previous shot: use it only to know what is new. Describe only the current shot (the other images); never describe the previous shot."
        )
    if context.strip():
        lines.append(
            "Do not repeat information already present in this dialogue context:\n"
            + context.strip()
        )
    lines.append(
        'In "people" give one entry {"label", "label_ca"} for each visible person WITHOUT a name from the '
        'list: label is a short distinctive English label such as "the red-haired man" (hair, clothes), '
        "label_ca its Catalan form with article such as \"l'home pèl-roig\". If a person matches one of the "
        '"Recurring unnamed people" given, reuse exactly that label and use that same label in '
        '"description"; otherwise create a new short distinctive one. Do not label named characters.'
    )
    if known_people:
        lines.append("Recurring unnamed people already described (reuse the exact label if the same person appears):\n"
                     + "\n".join(f"- {p}" for p in known_people))
    lines.append('Answer as JSON with the keys "description", "on_screen_text" and "people".')
    return "\n".join(lines)


def clean_on_screen_text(text: str) -> str:
    """Colapsa espacios; vacío si tiene menos de MIN_ON_SCREEN_LETTERS letras."""
    collapsed = " ".join((text or "").split())
    if sum(c.isalpha() for c in collapsed) < MIN_ON_SCREEN_LETTERS:
        return ""
    return collapsed


def describe(gap: Gap, frames: list[Path], context: str = "", sheet_hint: str = "",
             known_people: tuple[str, ...] | list[str] = ()) -> VisionResult:
    """Describe el hueco con Gemini (modelo de `settings.gemini_model`)."""
    prompt = build_prompt(gap.prev_shot is not None, context, sheet_hint, known_people)
    raw = describe_images(frames, prompt, response_schema=RESPONSE_SCHEMA)
    try:
        result = VisionResult.model_validate_json(raw)
    except ValueError as exc:  # pydantic ValidationError hereda de ValueError
        raise ValueError(f"Respuesta de Gemini no válida: {raw[:300]!r}") from exc
    return result.model_copy(
        update={"on_screen_text": clean_on_screen_text(result.on_screen_text)}
    )
