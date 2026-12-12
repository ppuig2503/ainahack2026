"""Eventos de una ventana viendo su VÍDEO (VISION_INPUT="video"): clip 360p sin audio a Gemini.

El clip se corta con ffmpeg ([inicio, fin] de la ventana, h264, -an) y se guarda en caché. Si pesa más de
EVENTS_VIDEO_MAX_MB, `ClipTooLarge` hace que la ventana vuelva a la graella. Los tiempos del modelo son
relativos al clip y se pasan a absolutos. Un texto en pantalla visto en el vídeo solo se conserva si un
fotograma suelto lo confirma (guarda anti-alucinación).
"""

from __future__ import annotations

import dataclasses
import logging
import subprocess
from pathlib import Path
from typing import Callable

from .. import config
from ..clients.gemini import describe_images, describe_video
from ..config import (EVENTS_PER_WINDOW, EVENTS_TEXT_CHECK_WIDTH, EVENTS_VIDEO_CRF, EVENTS_VIDEO_HEIGHT,
                      EVENTS_VIDEO_MAX_MB)
from .lookback import format_time
from .vision import FFMPEG_TIMEOUT_SECONDS, base_rules

log = logging.getLogger("descriu.pipeline")

VIDEO_EVENT_SCHEMA = {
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
            "visible_expressions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["t", "description", "on_screen_text", "importance", "place", "people",
                     "visible_expressions"],
    }}},
    "required": ["events"],
}


class ClipTooLarge(RuntimeError):
    """El clip de la ventana pesa más de EVENTS_VIDEO_MAX_MB."""


def clip_command(video: Path, window: tuple[float, float], out: Path) -> list[str]:
    """Orden ffmpeg: recorte de la ventana, EVENTS_VIDEO_HEIGHT p, h264, sin audio."""
    return ["ffmpeg", "-loglevel", "error", "-ss", f"{window[0]:.3f}", "-i", str(video),
            "-t", f"{window[1] - window[0]:.3f}", "-vf", f"scale=-2:{EVENTS_VIDEO_HEIGHT}",
            "-c:v", "libx264", "-crf", str(EVENTS_VIDEO_CRF), "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-an", "-movflags", "+faststart", str(out), "-y"]


def _run_ffmpeg(cmd: list[str], what: str) -> None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SECONDS * 4)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg no está instalado o no está en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg tardó demasiado en {what}") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg falló en {what}: {proc.stderr.strip()[:300]}")


def window_clip(video: Path, window: tuple[float, float], out_dir: Path,
                max_mb: float = EVENTS_VIDEO_MAX_MB) -> Path:
    """Clip de la ventana (en caché). ClipTooLarge si supera `max_mb` (por defecto EVENTS_VIDEO_MAX_MB)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / f"{video.stem}_clip_{window[0]:08.3f}_{window[1]:08.3f}.mp4"
    if not clip.exists():
        tmp = clip.with_suffix(".part.mp4")
        _run_ffmpeg(clip_command(video, window, tmp), f"cortar {window[0]:.1f}-{window[1]:.1f}s")
        tmp.replace(clip)
    size_mb = clip.stat().st_size / 1e6
    if size_mb > max_mb:
        raise ClipTooLarge(f"clip de {size_mb:.1f} MB (> {max_mb} MB)")
    return clip


def build_video_prompt(window: tuple[float, float], dialogue: str = "") -> str:
    """Prompt en inglés: mismas reglas que el de graella, con tiempos relativos al inicio del clip."""
    duration = window[1] - window[0]
    lines = base_rules()
    lines.append(
        f"The video is a silent {duration:.0f}-second clip (no audio) of the original video from"
        f" {format_time(window[0])} to {format_time(window[1])}. List the distinct visual events in it"
        f" that a blind viewer needs, at most {EVENTS_PER_WINDOW}, in time order. Each event: \"t\" ="
        " seconds FROM THE START OF THE CLIP when it happens (0 to the clip length), \"description\" = one"
        " short factual sentence in English, present tense, never just \"someone talks\";"
        " \"on_screen_text\" as described above; \"importance\" 0-3 (0 = irrelevant detail, 1 = ambient,"
        " 2 = helps follow the video, 3 = essential to understand it); \"place\" = short English phrase"
        " for where it takes place; \"people\" = short appearance labels (clothes, hair, age) of the"
        " people who matter, empty list if none; \"visible_expressions\" = only expressions or gestures"
        " clearly VISIBLE in the picture (smiles, cries, frowns, shrugs, points, waves), never inferred"
        " emotions or intentions, empty list if none. Prefer what changes (actions, motion, effects, objects"
        " handled, a change of place) over what merely remains on screen, and report the RESULT of an"
        " action (how people look after a change, what is now in place, where they now are) rather than"
        " its start. Never identify anyone. Ignore channel logos, watermarks and bugs (such as \"3cat\","
        " \"Super3\", \"TV3\") as on-screen text."
    )
    if config.ENGINE_V4:
        from .events import KIND_RULE
        lines.append(KIND_RULE)
    if dialogue.strip():
        lines.append("Dialogue heard in this window (the clip has no sound), with absolute times, for context"
                     " only: do not describe people talking and do not repeat what the dialogue says:\n"
                     + dialogue.strip())
    lines.append('Answer as JSON: {"events": [...]}.')
    return "\n".join(lines)


def _check_frame(video: Path, t: float, out: Path) -> Path:
    _run_ffmpeg(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                 "-vf", f"scale={EVENTS_TEXT_CHECK_WIDTH}:-2", "-q:v", "3", str(out), "-y"], f"fotograma {t:.1f}s")
    return out


def confirm_text(video: Path, t: float, text: str, frames_dir: Path) -> bool:
    """¿Se ve ese texto exacto en el fotograma de `t`? (una llamada de imagen a Gemini, sí/no)."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    frame = _check_frame(video, t, frames_dir / f"{video.stem}_textcheck_{t:09.3f}.jpg")
    prompt = (f'Is this exact text clearly visible in the image, as prominent on-screen text (not a'
              f' channel logo)? Text: "{text}". Answer only "yes" or "no".')
    return describe_images([frame], prompt).strip().lower().startswith("yes")


def guard_text(events: list, video: Path, frames_dir: Path,
               check: Callable[[Path, float, str, Path], bool] = confirm_text) -> list:
    """Quita el texto en pantalla de los eventos cuyo texto no confirma `check` (o si la comprobación falla)."""
    out = []
    for e in events:
        if e.on_screen_text:
            try:
                ok = check(video, e.t, e.on_screen_text, frames_dir)
            except Exception as exc:  # noqa: BLE001
                log.warning("comprobación de texto falló (%s): se descarta %r", exc, e.on_screen_text)
                ok = False
            if not ok:
                e = dataclasses.replace(e, on_screen_text="")
        out.append(e)
    return out


def describe_events_video(video: Path, window: tuple[float, float], dialogue: str, frames_dir: Path) -> list:
    """Eventos de la ventana viendo su clip (una llamada, más una por texto en pantalla a confirmar)."""
    from .events import parse_events, with_kind

    clip = window_clip(Path(video), window, frames_dir.parent / "clips")
    raw = describe_video(clip.read_bytes(), build_video_prompt(window, dialogue), response_schema=with_kind(VIDEO_EVENT_SCHEMA) if config.ENGINE_V4 else VIDEO_EVENT_SCHEMA)
    return guard_text(parse_events(raw, window, offset=window[0]), Path(video), frames_dir)
