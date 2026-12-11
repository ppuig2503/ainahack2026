"""T8. Ingesta: del vídeo saca el audio (WAV 16 kHz mono) y los cambios de plano.

    from backend.app.pipeline.ingest import ingest
    result = ingest("data/videos/merli.mp4")
    result.audio_path   # data/cache/merli/audio_16k.wav
    result.duration     # 56.84
    result.shots        # [Shot(start=0.0, end=3.2), ...]

Todo local: ffmpeg por subprocess y PySceneDetect (ContentDetector), sin red.
El WAV se guarda en la caché y se reutiliza si ya existe y es más nuevo que el vídeo.

Uso por línea de comandos (prueba rápida):

    python -m backend.app.pipeline.ingest data/videos/*.mp4
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from backend.app.config import settings

SAMPLE_RATE = 16_000
# Umbral del ContentDetector (por defecto 27). Más bajo = más cortes detectados.
SCENE_THRESHOLD: float = 27.0
# Duración mínima de un plano, en segundos (evita cortes espurios por flashes).
MIN_SHOT_SECONDS: float = 0.5


@dataclass(frozen=True)
class Shot:
    """Un plano: intervalo [start, end) en segundos."""

    start: float
    end: float


@dataclass
class IngestResult:
    video_id: str
    video_path: Path
    audio_path: Path
    duration: float
    shots: list[Shot] = field(default_factory=list)

    @property
    def cuts(self) -> list[float]:
        """Instantes de cambio de plano (inicio de cada plano salvo el primero)."""
        return [s.start for s in self.shots[1:]]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["video_path"] = str(self.video_path)
        d["audio_path"] = str(self.audio_path)
        return d


def _run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} falló ({proc.returncode}): {proc.stderr.strip()[-500:]}")
    return proc.stdout


def probe_duration(video_path: Path) -> float:
    out = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
    ])
    return float(out.strip())


def extract_audio(video_path: Path, audio_path: Path) -> Path:
    """Extrae el audio a WAV PCM 16 bits, 16 kHz, mono. Usa la caché si está al día."""
    if audio_path.exists() and audio_path.stat().st_mtime >= video_path.stat().st_mtime:
        return audio_path
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = audio_path.with_suffix(".tmp.wav")
    _run([
        "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(tmp),
    ])
    tmp.replace(audio_path)
    return audio_path


def detect_shots(video_path: Path, duration: float, threshold: float = SCENE_THRESHOLD) -> list[Shot]:
    """Detecta planos con PySceneDetect (ContentDetector)."""
    from scenedetect import ContentDetector, detect

    scenes = detect(
        str(video_path),
        ContentDetector(threshold=threshold, min_scene_len=_min_scene_frames(video_path)),
    )
    if not scenes:
        return [Shot(0.0, round(duration, 3))]
    shots = [Shot(round(a.get_seconds(), 3), round(b.get_seconds(), 3)) for a, b in scenes]
    # Que el último plano llegue al final real (el contenedor puede diferir unos ms).
    last = shots[-1]
    shots[-1] = Shot(last.start, round(max(last.end, duration), 3))
    return shots


def _min_scene_frames(video_path: Path) -> int:
    out = _run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
        "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
    ]).strip()
    num, _, den = out.partition("/")
    fps = float(num) / float(den or 1)
    return max(1, round(fps * MIN_SHOT_SECONDS))


def ingest(video_path: str | Path, cache_dir: Path | None = None) -> IngestResult:
    """Audio 16 kHz mono en la caché + duración + lista de planos."""
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    video_id = video_path.stem
    cache = (cache_dir or settings.cache_dir) / video_id
    duration = probe_duration(video_path)
    audio_path = extract_audio(video_path, cache / "audio_16k.wav")
    shots = detect_shots(video_path, duration)
    return IngestResult(video_id, video_path, audio_path, round(duration, 3), shots)


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        t0 = time.perf_counter()
        res = ingest(arg)
        dt = time.perf_counter() - t0
        print(f"# {res.video_id}: {len(res.shots)} planos, {res.duration:.2f} s, {dt:.2f} s de proceso")
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
