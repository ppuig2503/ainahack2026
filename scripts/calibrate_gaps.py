"""T17: calibra el umbral mínimo de hueco y evalúa el modo extendido (pausa).

Procesa cada vídeo con varios umbrales (APIs reales, caché aparte) y calcula
solapamiento con la voz, cobertura, frases cortas y coste de las pausas.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import wave
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import MIN_GAP_SECONDS
from backend.app.pipeline.gaps import detect_speech
from backend.app.pipeline.ingest import ingest
from backend.app.pipeline.orchestrator import Steps, default_steps, process

VIDEOS = ("merli", "pa_negre", "plats_bruts")
THRESHOLDS = (2.0, 1.5, 1.2)
VIDEO_DIR = ROOT / "data" / "videos"
DOC = ROOT / "docs" / "calibracion.md"
DEFAULT_CACHE = ROOT / "data" / "cache" / "calibration"
OVERLAP_TOLERANCE_S = 0.1
CLIP_TOLERANCE_S = 0.05
MIN_WORDS = 4
RELEVANT_IMPORTANCE = 2


# --- Métricas puras ---------------------------------------------------------

def overlap_seconds(start: float, length: float, speech: list[tuple[float, float]]) -> float:
    """Segundos de [start, start+length] que caen sobre tramos con voz."""
    end = start + length
    return sum(max(0.0, min(end, b) - max(start, a)) for a, b in speech)


def shot_index(t: float, shots: list[tuple[float, float]]) -> int | None:
    for i, (a, b) in enumerate(shots):
        if a <= t < b:
            return i
    return len(shots) - 1 if shots and t >= shots[-1][0] else None


def described_shots(segs: list[dict], shots: list[tuple[float, float]]) -> set[int]:
    return {i for s in segs if (i := shot_index(s["start"], shots)) is not None}


def relevant_shots(runs: list[dict], shots: list[tuple[float, float]]) -> set[int]:
    """Planos con algún segmento de importancia >= 2 en cualquier umbral."""
    out: set[int] = set()
    for run in runs:
        keep = [s for s in run["segments"] if (s.get("importance") or 0) >= RELEVANT_IMPORTANCE]
        out |= described_shots(keep, shots)
    return out


def coverage(relevant: set[int], described: set[int]) -> float:
    return len(relevant & described) / len(relevant) if relevant else 1.0


def segment_overlap(seg: dict, speech: list[tuple[float, float]]) -> float:
    """En pausa el vídeo está parado: no hay solape con la voz."""
    if seg["mode"] == "pause":
        return 0.0
    return overlap_seconds(seg["start"], seg["wav"], speech)


def voice_metrics(segs: list[dict], speech: list[tuple[float, float]]) -> dict:
    overlaps = [segment_overlap(s, speech) for s in segs]
    return {
        "overlap_s": round(sum(overlaps), 2),
        "overlap_segments": sum(o > OVERLAP_TOLERANCE_S for o in overlaps),
        "clipped": sum(s["mode"] == "duck" and s["wav"] > s["end"] - s["start"] + CLIP_TOLERANCE_S
                       for s in segs),
    }


def short_flags(segs: list[dict]) -> list[dict]:
    return [s for s in segs if len(s["text"].split()) < MIN_WORDS]


def pause_metrics(segs: list[dict], duration: float) -> dict:
    minutes = duration / 60 if duration > 0 else 1.0
    pauses = [s for s in segs if s["mode"] == "pause"]
    return {
        "pauses_per_min": round(len(pauses) / minutes, 2),
        "added_s": round(sum(s["wav"] for s in pauses), 2),
        "pauses_per_min_forced": round(len(segs) / minutes, 2),
        "added_s_forced": round(sum(s["wav"] for s in segs), 2),
    }


def qualifies(runs: list[dict]) -> bool:
    return all(r["overlap_segments"] == 0 and r["clipped"] == 0 and not r["short"] for r in runs)


def recommend(by_threshold: dict[float, list[dict]]) -> tuple[float, str]:
    """Umbral más bajo sin solapes, recortes ni frases cortas; si no hay, el actual."""
    for t in sorted(by_threshold):
        if qualifies(by_threshold[t]):
            return t, f"{t:g} s es el umbral más bajo sin solapes, recortes ni frases cortas."
    return MIN_GAP_SECONDS, (f"Ningún umbral cumple todos los criterios; se mantiene {MIN_GAP_SECONDS:g} s.")


# --- E/S ---------------------------------------------------------------------

def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def recording_steps(importance: dict[float, int]) -> Steps:
    """Pasos reales que apuntan la importancia decidida de cada hueco (clave: inicio)."""
    steps = default_steps(False)
    inner = steps.decide

    def decide(gap, *args, **kwargs):
        dec = inner(gap, *args, **kwargs)
        importance[round(gap.start, 3)] = int(dec.importance)
        return dec

    return dataclasses.replace(steps, decide=decide)


def collect_segments(manifest, out_dir: Path, importance: dict[float, int]) -> list[dict]:
    segs = []
    for n, s in enumerate(manifest.segments, 1):
        segs.append({"start": s.start, "end": s.end, "mode": s.mode, "text": s.text.get("ca", ""),
                     "wav": wav_duration(out_dir / f"ad{n}.wav"),
                     "importance": importance.get(round(s.start, 3))})
    return segs


async def run_one(video: Path, threshold: float, cache_dir: Path) -> dict:
    importance: dict[float, int] = {}
    cdir = cache_dir / f"{threshold:g}"
    manifest = await process(video, min_gap=threshold, force=True, steps=recording_steps(importance),
                             cache_dir=cdir)
    ing = ingest(video, cdir)
    out_dir = cdir / ing.video_id
    meta_gaps = _n_gaps(out_dir)
    return {"threshold": threshold, "n_gaps": meta_gaps, "segments": collect_segments(manifest, out_dir, importance),
            "audio": ing.audio_path, "shots": [(s.start, s.end) for s in ing.shots], "duration": ing.duration}


def _n_gaps(out_dir: Path) -> int:
    import json
    return json.loads((out_dir / "meta.json").read_text())["timings"]["n_gaps"]


def summarize(runs: list[dict], speech: list[tuple[float, float]]) -> list[dict]:
    shots, duration = runs[0]["shots"], runs[0]["duration"]
    relevant = relevant_shots(runs, shots)
    rows = []
    for r in runs:
        segs = r["segments"]
        rows.append({"threshold": r["threshold"], "n_gaps": r["n_gaps"], "n_segments": len(segs),
                     "coverage": coverage(relevant, described_shots(segs, shots)),
                     "short": short_flags(segs), **voice_metrics(segs, speech),
                     **pause_metrics(segs, duration)})
    return rows


# --- Documento ---------------------------------------------------------------

HEADER = ("| Umbral (s) | Huecos | Segmentos | Cobertura % | Solape s / segs | Recortados | Frases cortas "
          "| Pausas/min | Añade s | Pausas/min forz. | Añade s forz. |")


def table(rows: list[dict]) -> str:
    lines = [HEADER, "|" + "---|" * 11]
    for r in rows:
        lines.append(f"| {r['threshold']:g} | {r['n_gaps']} | {r['n_segments']} | {r['coverage'] * 100:.0f} "
                     f"| {r['overlap_s']:.2f} / {r['overlap_segments']} | {r['clipped']} | {len(r['short'])} "
                     f"| {r['pauses_per_min']} | {r['added_s']} | {r['pauses_per_min_forced']} "
                     f"| {r['added_s_forced']} |")
    return "\n".join(lines)


def doc_markdown(per_video: dict[str, list[dict]], chosen: float, reason: str, today: str) -> str:
    parts = ["# Calibración del umbral de hueco (T17)", "", f"Fecha: {today}", "",
             "## Método", "",
             "Cada vídeo se procesa con las APIs reales y con cada umbral (`min_gap`), sin tocar la caché de demo. "
             "Se mide: solape de la descripción con la voz del vídeo (VAD sobre el audio original; en modo pausa "
             "no cuenta porque el vídeo está parado), segmentos recortados (el audio dura más que el hueco en modo "
             "atenuado), frases de menos de 4 palabras (posible ininteligibilidad; hay que escucharlas) y cobertura "
             "(planos relevantes, con importancia >= 2 en algún umbral, que tienen descripción). "
             "Las columnas «forz.» suponen todos los segmentos en pausa, como el botón Modo estès del reproductor.",
             ""]
    for name, rows in per_video.items():
        parts += [f"## {name}", "", table(rows), ""]
        shorts = [(r["threshold"], s["text"]) for r in rows for s in r["short"]]
        if shorts:
            parts += ["Frases cortas: " + "; ".join(f"[{t:g} s] «{x}»" for t, x in shorts), ""]
    parts += ["## Recomendación", "", f"**MIN_GAP_SECONDS = {chosen:g}**. {reason}", "",
              "## Verificación manual", "",
              "- [ ] Escuchar las frases marcadas como cortas y confirmar que se entienden.",
              "- [ ] Reproducir merli en el reproductor web con Mode estès activado y confirmar que no hay cortes.", ""]
    return "\n".join(parts)


async def run_all(videos: list[str], thresholds: list[float], cache_dir: Path):
    per_video: dict[str, list[dict]] = {}
    for name in videos:
        video = VIDEO_DIR / f"{name}.mp4"
        runs = [await run_one(video, t, cache_dir) for t in thresholds]
        speech = detect_speech(runs[0]["audio"])
        per_video[name] = summarize(runs, speech)
        print(f"\n== {name} ==\n{table(per_video[name])}")
    return per_video


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--thresholds", type=float, nargs="+", default=list(THRESHOLDS))
    p.add_argument("--videos", nargs="+", default=list(VIDEOS))
    p.add_argument("--no-write-doc", action="store_true")
    p.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    args = p.parse_args()
    per_video = asyncio.run(run_all(args.videos, args.thresholds, args.cache_dir.resolve()))
    by_t = {t: [next(r for r in rows if r["threshold"] == t) for rows in per_video.values()]
            for t in args.thresholds}
    chosen, reason = recommend(by_t)
    print(f"\nRecomendación: {chosen:g} s. {reason}")
    if not args.no_write_doc:
        DOC.write_text(doc_markdown(per_video, chosen, reason, date.today().isoformat()))
        print(f"Escrito {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
