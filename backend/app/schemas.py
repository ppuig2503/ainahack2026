"""Contrato del segmento y del manifiesto (T4).

Es el punto de unión entre el backend y el reproductor. No se cambia sin avisar
a todo el equipo. Ejemplo:

    {
      "video_id": "demo1",
      "duration": 52.4,
      "segments": [
        {
          "kind": "ad",
          "start": 12.0,
          "end": 14.6,
          "text": {"ca": "Una noia obre la porta del taller."},
          "audio_url": "/media/demo1/ad3.wav",
          "confidence": 0.93,
          "review": false,
          "mode": "duck"
        }
      ]
    }

`mode` vale "duck" (atenuar el vídeo al 25 %) o "pause" (modo extendido:
pausar, locutar y reanudar).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Segment(BaseModel):
    """Una audiodescripción colocada en un hueco del vídeo."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["ad"] = "ad"
    start: float = Field(ge=0, description="Inicio en segundos desde el principio del vídeo.")
    end: float = Field(gt=0, description="Fin en segundos.")
    text: dict[str, str] = Field(description='Texto por idioma; siempre incluye "ca".')
    audio_url: str = Field(description="Ruta del audio servida por el backend, p. ej. /media/demo1/ad3.wav")
    confidence: float = Field(ge=0, le=1)
    review: bool = False
    mode: Literal["duck", "pause"] = "duck"

    @field_validator("text")
    @classmethod
    def _text_has_catalan(cls, value: dict[str, str]) -> dict[str, str]:
        if not value.get("ca", "").strip():
            raise ValueError('text debe incluir una frase no vacía en "ca"')
        return value

    @model_validator(mode="after")
    def _end_after_start(self) -> "Segment":
        if self.end <= self.start:
            raise ValueError(f"end ({self.end}) debe ser mayor que start ({self.start})")
        return self


class Manifest(BaseModel):
    """Todo lo que el reproductor necesita para un vídeo."""

    model_config = ConfigDict(extra="forbid")

    video_id: str = Field(min_length=1)
    duration: float = Field(gt=0, description="Duración del vídeo en segundos.")
    segments: list[Segment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _segments_inside_video(self) -> "Manifest":
        previous_end = 0.0
        for i, seg in enumerate(self.segments):
            if seg.end > self.duration + 1e-6:
                raise ValueError(f"segments[{i}] termina después del final del vídeo")
            if seg.start < previous_end - 1e-6:
                raise ValueError(f"segments[{i}] se solapa con el anterior o no está ordenado por start")
            previous_end = seg.end
        return self


class StreamSegment(Segment):
    """Segmento del streaming (fase 2): como `Segment`, con un `id` estable `ad-<start>`."""

    id: str = Field(pattern=r"^ad-\d+\.\d{2}$")


def stream_segment_id(start: float) -> str:
    """Id estable del segmento a partir de su inicio: `ad-91.00`."""
    return f"ad-{start:.2f}"
