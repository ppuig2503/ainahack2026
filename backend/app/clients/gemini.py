"""Cliente de Gemini (modelo de visión externo, gemini-3.8-flash por defecto).

T4 deja aquí la conexión y la firma tipada. La lógica la implementan T5
(prueba con una imagen) y T10 (descripción de los fotogramas de un hueco).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import settings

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


def describe_images(
    images: list[Path | bytes],
    prompt: str,
    *,
    model: str | None = None,
    response_schema: dict[str, Any] | None = None,
) -> str:
    """Envía fotogramas y un prompt a Gemini y devuelve el texto (JSON si hay schema)."""
    raise NotImplementedError("T5/T10: implementar describe_images() con Gemini")
