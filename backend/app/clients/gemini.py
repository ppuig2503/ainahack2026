"""Cliente de Gemini (modelo de visión externo, gemini-3.8-flash por defecto).

Admite una o varias imágenes y salida estructurada para el pipeline de visión.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import GEMINI_TEMPERATURE, settings

if TYPE_CHECKING:  # evita importar google-genai si no se usa
    from google import genai


class MissingGeminiKeyError(RuntimeError):
    """No hay clave de Gemini en el entorno (.env)."""


@lru_cache(maxsize=1)
def get_client() -> "genai.Client":
    """Cliente de google-genai con la clave de .env."""
    if not settings.has_gemini_key:
        raise MissingGeminiKeyError("Falta GEMINI_API_KEY en .env")
    from google import genai

    return genai.Client(api_key=settings.gemini_api_key)


def _generation_config(types: Any, response_schema: dict[str, Any] | None) -> Any:
    """Temperatura mínima (respuestas lo más repetibles posible) y JSON estricto si hay schema."""
    if response_schema is None:
        return types.GenerateContentConfig(temperature=GEMINI_TEMPERATURE)
    return types.GenerateContentConfig(temperature=GEMINI_TEMPERATURE, response_mime_type="application/json",
                                       response_schema=response_schema)


def describe_images(
    images: list[Path | bytes],
    prompt: str,
    *,
    model: str | None = None,
    response_schema: dict[str, Any] | None = None,
) -> str:
    """Envía fotogramas y un prompt a Gemini y devuelve el texto (JSON si hay schema)."""
    from io import BytesIO

    from google.genai import types
    from PIL import Image

    if not images:
        raise ValueError("Se necesita al menos una imagen")
    parts = []
    for image in images:
        data = image if isinstance(image, bytes) else Path(image).read_bytes()
        with Image.open(BytesIO(data)) as decoded:
            mime_type = Image.MIME.get(decoded.format)
        if not mime_type:
            raise ValueError("Formato de imagen no reconocido")
        parts.append(types.Part.from_bytes(data=data, mime_type=mime_type))
    config = _generation_config(types, response_schema)
    response = get_client().models.generate_content(
        model=model or settings.gemini_model, contents=[prompt, *parts], config=config,
    )
    if not response.text or not response.text.strip():
        raise ValueError("Gemini devolvió una respuesta vacía")
    return response.text


def describe_video(data: bytes, prompt: str, *, model: str | None = None,
                   response_schema: dict[str, Any] | None = None) -> str:
    """Envía un clip mp4 (en línea, sin audio) y un prompt a Gemini; devuelve el texto (JSON si hay schema)."""
    from google.genai import types

    if not data:
        raise ValueError("Clip de vídeo vacío")
    config = _generation_config(types, response_schema)
    response = get_client().models.generate_content(
        model=model or settings.gemini_model,
        contents=[types.Part.from_bytes(data=data, mime_type="video/mp4"), prompt], config=config)
    if not response.text or not response.text.strip():
        raise ValueError("Gemini devolvió una respuesta vacía")
    return response.text
