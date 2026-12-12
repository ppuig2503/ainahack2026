"""Mirada atrás: ventana de lo ocurrido antes del hueco y graella de fotogramas.

`add_lookback` fija para cada hueco (menos la apertura) desde dónde mirar atrás
y los medios de los planos que caen en esa ventana. `pick_times` elige hasta
GRID_FRAMES instantes y `build_grid` los junta en UNA imagen con la hora en cada baldosa.
"""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

from ..config import (GRID_COLUMNS, GRID_DEDUPE_SECONDS, GRID_FRAMES, GRID_TILE_WIDTH,
                      LOOKBACK_MAX_SECONDS)
from .gaps import Gap
from .ingest import Shot

FFMPEG_TIMEOUT_SECONDS = 60


def shot_mids(shots: list[Shot], start: float, end: float) -> tuple[float, ...]:
    """Medios de los planos que se solapan con [start, end], recortados a la ventana."""
    mids = []
    for s in shots:
        lo, hi = max(s.start, start), min(s.end, end)
        if hi > lo:
            mids.append(round((lo + hi) / 2, 3))
    return tuple(mids)


def add_lookback(gaps: list[Gap], shots: list[Shot]) -> list[Gap]:
    """Huecos con `look_from` y `look_mids`; la apertura se queda sin mirada atrás."""
    out: list[Gap] = []
    prev_end = 0.0
    for g in gaps:
        if g.opening:
            out.append(g)
        else:
            look_from = round(max(prev_end, g.start - LOOKBACK_MAX_SECONDS), 3)
            out.append(dataclasses.replace(
                g, look_from=look_from, look_mids=shot_mids(shots, look_from, g.end)))
        prev_end = g.end
    return out


def _dedupe(times: list[float]) -> list[float]:
    kept: list[float] = []
    for t in sorted(times):
        if not kept or t - kept[-1] > GRID_DEDUPE_SECONDS:
            kept.append(t)
    return kept


def _fill_largest_gaps(times: list[float], start: float, end: float,
                       frames: int = GRID_FRAMES) -> list[float]:
    """Añade, hasta `frames`, el punto medio del mayor tramo sin fotograma."""
    out = list(times)
    while len(out) < frames:
        edges = [start, *out, end]
        width, i = max((edges[k + 1] - edges[k], k) for k in range(len(edges) - 1))
        if width < 2 * GRID_DEDUPE_SECONDS:
            break
        out = sorted([*out, (edges[i] + edges[i + 1]) / 2])
    return out


def pick_times(look_from: float, end: float, mids: tuple[float, ...],
               frames: int = GRID_FRAMES) -> list[float]:
    """Hasta `frames` instantes ordenados: medios de plano y relleno uniforme."""
    times = _dedupe([m for m in mids if look_from <= m <= end])
    if len(times) > frames:  # demasiados planos: muestra repartida
        step = (len(times) - 1) / (frames - 1)
        times = [times[round(i * step)] for i in range(frames)]
    return [round(t, 3) for t in _fill_largest_gaps(times, look_from, end, frames)]


def format_time(t: float) -> str:
    """m:ss."""
    s = int(t)
    return f"{s // 60}:{s % 60:02d}"


def _extract_small(video: Path, t: float, out: Path) -> None:
    cmd = ["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
           "-vf", f"scale={GRID_TILE_WIDTH}:-2", "-q:v", "4", str(out), "-y"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SECONDS)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg no está instalado o no está en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg tardó demasiado extrayendo t={t:.2f}s") from exc
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"ffmpeg falló en t={t:.2f}s: {proc.stderr.strip()[:300]}")


def build_grid(video: Path, times: list[float], out: Path, columns: int = GRID_COLUMNS) -> Path:
    """Una sola imagen JPEG con los fotogramas en `times` (en orden) y su hora en cada baldosa."""
    from PIL import Image, ImageDraw

    tiles = []
    for t in times:
        tmp = out.with_name(f"{out.stem}_tile_{t:08.3f}.jpg")
        _extract_small(video, t, tmp)
        with Image.open(tmp) as im:
            tiles.append((t, im.convert("RGB")))
        tmp.unlink(missing_ok=True)
    w, h = tiles[0][1].size
    rows = -(-len(tiles) // columns)
    sheet = Image.new("RGB", (w * columns, h * rows), "black")
    draw = ImageDraw.Draw(sheet)
    for i, (t, im) in enumerate(tiles):
        x, y = (i % columns) * w, (i // columns) * h
        sheet.paste(im.resize((w, h)), (x, y))
        label = format_time(t)
        draw.rectangle([x, y, x + 8 * len(label) + 8, y + 16], fill="black")
        draw.text((x + 4, y + 2), label, fill="yellow")
    sheet.save(out, quality=85)
    return out
