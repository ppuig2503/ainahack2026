"""Diálogo con tiempos: Whisper por tramo de voz, de forma perezosa y con caché.

Los tramos de voz de Silero se unen si están a menos de DIALOGUE_MERGE_SECONDS y se
parten si superan DIALOGUE_MAX_REGION_SECONDS. Solo se transcriben los tramos que
solapan con las ventanas de mirada atrás [look_from - DIALOGUE_PRELOOK_SECONDS, end]
de los huecos que se procesan; cada transcripción se guarda en
<vídeo>/dialogue/<inicio>_<fin>.json. Un tramo que falla se omite (no se cachea).
"""

from __future__ import annotations

import json
import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..config import (DIALOGUE_MAX_REGION_SECONDS, DIALOGUE_MAX_WORDS, DIALOGUE_MERGE_SECONDS,
                      DIALOGUE_MIN_REGION_SECONDS, DIALOGUE_PRELOOK_SECONDS)
from .gaps import Gap

log = logging.getLogger("descriu.pipeline")

Region = tuple[float, float]


@dataclass(frozen=True)
class DialogueLine:
    start: float
    end: float
    text: str


def merge_regions(regions: list[Region], merge_seconds: float = DIALOGUE_MERGE_SECONDS) -> list[Region]:
    """Une los tramos separados por menos de `merge_seconds`."""
    merged: list[Region] = []
    for start, end in sorted(regions):
        if merged and start - merged[-1][1] < merge_seconds:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def split_region(region: Region, max_seconds: float = DIALOGUE_MAX_REGION_SECONDS) -> list[Region]:
    """Parte un tramo largo en trozos iguales de como mucho `max_seconds`."""
    start, end = region
    parts = max(1, -(-(end - start) // max_seconds))  # techo
    step = (end - start) / parts
    return [(round(start + k * step, 3), round(start + (k + 1) * step, 3)) for k in range(int(parts))]


def dialogue_regions(speech: list[Region]) -> list[Region]:
    """Tramos a transcribir: unidos, partidos y sin los demasiado cortos."""
    out: list[Region] = []
    for region in merge_regions(speech):
        if region[1] - region[0] >= DIALOGUE_MIN_REGION_SECONDS:
            out += split_region(region)
    return out


def window_of(gap: Gap) -> Region:
    """Ventana de diálogo de un hueco: [look_from - PRELOOK, end] (la apertura mira su propio span)."""
    if gap.look_from is None:
        return gap.start, gap.end
    return max(0.0, gap.look_from - DIALOGUE_PRELOOK_SECONDS), gap.end


def _overlaps(region: Region, window: Region) -> bool:
    return region[0] < window[1] and region[1] > window[0]


def regions_for(regions: list[Region], gaps: list[Gap]) -> list[Region]:
    """Tramos que solapan con alguna ventana de los huecos dados (sin repetir)."""
    windows = [window_of(g) for g in gaps]
    return [r for r in regions if any(_overlaps(r, w) for w in windows)]


def regions_in_windows(regions: list[Region], windows: list[Region]) -> list[Region]:
    """Tramos que solapan con alguna de las ventanas dadas."""
    return [r for r in regions if any(_overlaps(r, w) for w in windows)]


def _cache_path(out_dir: Path, region: Region) -> Path:
    return out_dir / "dialogue" / f"{region[0]:.2f}_{region[1]:.2f}.json"


def load_cached(out_dir: Path, region: Region) -> str | None:
    try:
        return json.loads(_cache_path(out_dir, region).read_text())["text"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cached(out_dir: Path, region: Region, text: str) -> None:
    path = _cache_path(out_dir, region)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"start": region[0], "end": region[1], "text": text}, ensure_ascii=False))
    tmp.replace(path)


def transcribe_cached(transcribe: Callable[[Path, float, float], str], audio: Path, out_dir: Path,
                      region: Region) -> DialogueLine | None:
    """Línea del tramo: de la caché o transcrita; un fallo se registra y devuelve None."""
    text = load_cached(out_dir, region)
    if text is None:
        try:
            text = transcribe(audio, region[0], region[1]).strip()
        except Exception as exc:  # noqa: BLE001
            log.warning("dialogue: tramo %.1f-%.1f s sin transcribir: %s", region[0], region[1], exc)
            return None
        save_cached(out_dir, region, text)
    return DialogueLine(region[0], region[1], text) if text else None


def transcribe_region(audio_path: Path, start: float, end: float) -> str:
    """Whisper sobre el tramo [start, end] del WAV (se recorta a un fichero temporal)."""
    import soundfile as sf

    from ..clients import aina

    info = sf.info(str(audio_path))
    first = int(start * info.samplerate)
    data, rate = sf.read(str(audio_path), start=first, frames=max(1, int((end - start) * info.samplerate)),
                         dtype="float32")
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "region.wav"
        sf.write(str(clip), data, rate)
        return aina.transcribe(clip)


def lines_in_window(lines: list[DialogueLine], start: float, end: float,
                    max_words: int = DIALOGUE_MAX_WORDS) -> str:
    """Texto de las líneas que solapan con [start, end]; si pasa de `max_words` se quedan las últimas."""
    inside = sorted((ln for ln in lines if ln.start < end and ln.end > start), key=lambda ln: ln.start)
    words = " ".join(ln.text for ln in inside).split()
    return " ".join(words[-max_words:])


def lines_overlapping(lines: list[DialogueLine], start: float, end: float) -> list[DialogueLine]:
    return sorted((ln for ln in lines if ln.start < end and ln.end > start), key=lambda ln: ln.start)
