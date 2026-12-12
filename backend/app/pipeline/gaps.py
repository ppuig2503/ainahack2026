"""T9. Detección de huecos: tramos sin voz donde cabe una audiodescripción.

    from backend.app.pipeline.ingest import ingest
    from backend.app.pipeline.gaps import find_gaps
    res = ingest("data/videos/merli.mp4")
    gaps = find_gaps(res.audio_path, res.shots, min_gap=2.0)
    gaps[0]   # Gap(start=3.1, end=6.4, shot=Shot(...), prev_shot=Shot(...), shot_index=1)

Silero-VAD marca los tramos con voz; un hueco es lo que queda entre ellos (música
y ambiente cuentan como hueco). Si el vídeo no tiene voz, cada plano es un hueco.
Todo local, sin red.

Para comparar umbrales (experimento de T17) sin repetir el VAD:

    speech = detect_speech(res.audio_path)
    for g in (2.0, 1.5, 1.2):
        gaps_from_speech(speech, res.shots, res.duration, min_gap=g)

Línea de comandos:

    python -m backend.app.pipeline.gaps data/videos/*.mp4 --min-gap 2 1.5 1.2
"""

from __future__ import annotations

import argparse
import time
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from backend.app import config
from backend.app.pipeline.ingest import SAMPLE_RATE, Shot

# Probabilidad mínima de voz de Silero (por defecto 0,5).
VAD_THRESHOLD: float = 0.5
# Margen que Silero añade a cada lado de un tramo de voz, en ms.
SPEECH_PAD_MS: int = 30
# Silencio mínimo dentro de una frase para cortarla en dos tramos de voz, en ms.
MIN_SILENCE_MS: int = 100
# Tolerancia de coma flotante al comparar con min_gap.
_EPS = 1e-6


@dataclass(frozen=True)
class Gap:
    """Un hueco sin voz [start, end) en segundos.

    `shot` es el plano que más se solapa con el hueco (el que se describirá) y
    `prev_shot` el anterior a ese (None si es el primero), para dar contexto.
    """

    start: float
    end: float
    shot: Shot
    prev_shot: Shot | None
    shot_index: int
    opening: bool = False  # descripción inicial (t=0), ver pipeline/opening.py
    look_from: float | None = None  # inicio de la mirada atrás (pipeline/lookback.py)
    look_mids: tuple[float, ...] = ()  # medios de los planos dentro de la ventana

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)

    def to_dict(self) -> dict:
        return {**asdict(self), "duration": self.duration}


@lru_cache(maxsize=1)
def _model():
    from silero_vad import load_silero_vad

    return load_silero_vad()


def _read_wav(wav_path: Path):
    import soundfile as sf
    import torch

    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    if sr != SAMPLE_RATE:
        raise ValueError(f"{wav_path}: se esperaba audio a {SAMPLE_RATE} Hz y es de {sr} Hz")
    return torch.from_numpy(data.mean(axis=1))


@lru_cache(maxsize=8)
def _detect_cached(path: str, size: int, mtime: float, threshold: float, pad_ms: int,
                   min_silence_ms: int) -> tuple[tuple[float, float], ...]:
    from silero_vad import get_speech_timestamps

    audio = _read_wav(Path(path))
    stamps = get_speech_timestamps(
        audio, _model(), threshold=threshold, sampling_rate=SAMPLE_RATE,
        speech_pad_ms=pad_ms, min_silence_duration_ms=min_silence_ms, return_seconds=True)
    return tuple((float(s["start"]), float(s["end"])) for s in stamps)


def detect_speech(
    wav_path: str | Path,
    threshold: float = VAD_THRESHOLD,
    speech_pad_ms: int = SPEECH_PAD_MS,
    min_silence_ms: int = MIN_SILENCE_MS,
) -> list[tuple[float, float]]:
    """Tramos con voz [(start, end), ...] en segundos, ordenados (memoizado por fichero y parámetros)."""
    st = Path(wav_path).stat()
    return list(_detect_cached(str(wav_path), st.st_size, st.st_mtime, threshold, speech_pad_ms,
                               min_silence_ms))


def _main_shot(start: float, end: float, shots: list[Shot]) -> int:
    """Índice del plano que más se solapa con [start, end)."""
    overlaps = [min(end, s.end) - max(start, s.start) for s in shots]
    return max(range(len(shots)), key=overlaps.__getitem__)


def _make_gap(start: float, end: float, shots: list[Shot], idx: int | None = None) -> Gap:
    if idx is None:
        idx = _main_shot(start, end, shots)
    return Gap(
        start=round(start, 3),
        end=round(end, 3),
        shot=shots[idx],
        prev_shot=shots[idx - 1] if idx > 0 else None,
        shot_index=idx,
    )


def ad_margins(start: float, end: float, after_speech: bool, before_speech: bool) -> tuple[float, float]:
    """(v4) El hueco [start, end) con los márgenes de la AD profesional: entra AD_LEAD_IN_SECONDS después de
    la frase anterior y acaba AD_TAIL_MARGIN_SECONDS antes de la siguiente, sin dejarlo nunca por debajo de
    AD_MIN_EFFECTIVE_SECONDS (ni de lo que medía si ya era menor). Solo se recorta el lado que toca voz."""
    raw = end - start
    lead = min(config.AD_LEAD_IN_SECONDS, max(0.0, raw - config.AD_MIN_EFFECTIVE_SECONDS) / 2) if after_speech else 0.0
    slack = max(0.0, raw - lead - config.AD_MIN_EFFECTIVE_SECONDS)
    tail = min(config.AD_TAIL_MARGIN_SECONDS, slack / 2) if before_speech else 0.0
    return start + lead, end - tail


def gaps_from_speech(
    speech: list[tuple[float, float]],
    shots: list[Shot],
    duration: float | None = None,
    min_gap: float | None = None,
) -> list[Gap]:
    """Huecos de al menos `min_gap` s (por defecto `config.min_gap()`) entre los tramos de voz dados.

    Con ENGINE_V4, cada hueco se recorta con `ad_margins` (el filtro `min_gap` mira la duración bruta).
    El primer hueco, si empieza antes de OPENING_MERGE_SECONDS, no se recorta: es la apertura y debe
    comportarse igual que sin v4.
    """
    if not shots:
        raise ValueError("hace falta al menos un plano")
    min_gap = config.min_gap() if min_gap is None else min_gap
    duration = max(duration or 0.0, shots[-1].end)

    if not speech:  # Sin diálogo: cada plano es un hueco.
        return [
            _make_gap(s.start, s.end, shots, i)
            for i, s in enumerate(shots)
            if s.end - s.start >= min_gap - _EPS
        ]

    gaps: list[Gap] = []
    cursor = 0.0
    regions = sorted(speech)
    last = len(regions)  # índice del final del vídeo en la lista de abajo
    for k, (s_start, s_end) in enumerate(regions + [(duration, duration)]):
        if s_start - cursor >= min_gap - _EPS:
            start, end = cursor, s_start
            if config.ENGINE_V4 and not (not gaps and cursor < config.OPENING_MERGE_SECONDS):
                # tras voz si ya hubo un tramo antes (k > 0); antes de voz si no es el final del vídeo
                start, end = ad_margins(cursor, s_start, after_speech=k > 0, before_speech=k < last)
            gaps.append(_make_gap(start, end, shots))
        cursor = max(cursor, s_end)
    return gaps


def find_gaps(
    wav: str | Path,
    shots: list[Shot],
    min_gap: float | None = None,
    duration: float | None = None,
) -> list[Gap]:
    """Huecos sin voz de al menos `min_gap` segundos (por defecto `config.min_gap()`: 2,0 s; 1,2 s con v4)."""
    return gaps_from_speech(detect_speech(wav), shots, duration, min_gap)


if __name__ == "__main__":
    from backend.app.pipeline.ingest import ingest

    p = argparse.ArgumentParser(description="Huecos sin voz por vídeo y umbral.")
    p.add_argument("videos", nargs="+")
    p.add_argument("--min-gap", type=float, nargs="+", default=[config.min_gap()])
    p.add_argument("-v", "--verbose", action="store_true", help="lista cada hueco")
    args = p.parse_args()

    for video in args.videos:
        res = ingest(video)
        t0 = time.perf_counter()
        speech = detect_speech(res.audio_path)
        dt = time.perf_counter() - t0
        talk = sum(b - a for a, b in speech)
        print(f"# {res.video_id}: {res.duration:.1f} s, {len(res.shots)} planos, "
              f"{len(speech)} tramos de voz ({talk:.1f} s), VAD {dt:.2f} s")
        for g in args.min_gap:
            gaps = gaps_from_speech(speech, res.shots, res.duration, g)
            total = sum(x.duration for x in gaps)
            print(f"  min_gap={g:.1f} s: {len(gaps)} huecos, {total:.1f} s en total")
            if args.verbose:
                for x in gaps:
                    print(f"    {x.start:7.2f}-{x.end:7.2f} ({x.duration:.2f} s) plano {x.shot_index}")
