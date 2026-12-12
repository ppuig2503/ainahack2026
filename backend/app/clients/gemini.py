"""Cliente de Gemini (modelo de visión externo, gemini-3.8-flash por defecto).

Admite una o varias imágenes y salida estructurada para el pipeline de visión.
"""

from __future__ import annotations

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..config import GEMINI_TEMPERATURE, settings

logger = logging.getLogger(__name__)

# Si la API rechaza thinking/media_resolution (400) se desactivan para el resto del proceso.
_extras_disabled = False
_warned_missing_fields: set[str] = set()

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


def _generation_config(types: Any, response_schema: dict[str, Any] | None, with_extras: bool = False) -> Any:
    """Temperatura mínima (respuestas lo más repetibles posible), JSON estricto si hay schema y, con
    `with_extras`, los campos de velocidad (thinking y resolución de medios) de los ajustes."""
    kwargs: dict[str, Any] = {"temperature": GEMINI_TEMPERATURE}
    if response_schema is not None:
        kwargs.update(response_mime_type="application/json", response_schema=response_schema)
    if with_extras:
        kwargs.update(_speed_config_kwargs(types))
    return types.GenerateContentConfig(**kwargs)


def _speed_config_kwargs(types: Any) -> dict[str, Any]:
    """Campos de velocidad (thinking y resolución de medios) según los ajustes y el SDK."""
    kwargs: dict[str, Any] = {}
    level = (settings.gemini_thinking_level or "").strip()
    if level:
        try:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=types.ThinkingLevel[level.upper()])
        except (AttributeError, KeyError, TypeError, ValueError):
            _warn_once("thinking_level", "El SDK instalado no admite thinking_level=%r", level)
    resolution = (settings.gemini_media_resolution or "").strip().upper()
    if resolution:
        if not resolution.startswith("MEDIA_RESOLUTION_"):
            resolution = f"MEDIA_RESOLUTION_{resolution}"
        try:
            if "media_resolution" not in types.GenerateContentConfig.model_fields:
                raise AttributeError("media_resolution")
            kwargs["media_resolution"] = types.MediaResolution[resolution]
        except (AttributeError, KeyError, TypeError, ValueError):
            _warn_once("media_resolution", "El SDK instalado no admite media_resolution=%r", resolution)
    return kwargs


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key not in _warned_missing_fields:
        _warned_missing_fields.add(key)
        logger.warning(message, *args)


def _has_extras() -> bool:
    return bool((settings.gemini_thinking_level or "").strip() or (settings.gemini_media_resolution or "").strip())


def _generate(model: str, contents: list[Any], types: Any, response_schema: dict[str, Any] | None,
              hedge_seconds: float | None = None) -> Any:
    """Llamada a Gemini con los extras de velocidad; si la API los rechaza (400) reintenta sin ellos.
    Con `hedge_seconds` > 0 (por defecto, el de los ajustes) lanza una petición de refuerzo si tarda."""

    def call() -> Any:
        global _extras_disabled
        use_extras = not _extras_disabled and _has_extras()
        try:
            return get_client().models.generate_content(
                model=model, contents=contents, config=_generation_config(types, response_schema, use_extras))
        except Exception as exc:
            if not use_extras or getattr(exc, "code", None) != 400:
                raise
            _extras_disabled = True
            logger.warning("Gemini rechazó thinking/media_resolution (400); se reintenta sin ellos "
                           "y no se volverán a enviar: %s", exc)
            return get_client().models.generate_content(
                model=model, contents=contents, config=_generation_config(types, response_schema))

    hedge = settings.gemini_hedge_seconds if hedge_seconds is None else hedge_seconds
    return _hedged(call, hedge)


def _hedged(call: Callable[[], Any], hedge_seconds: float) -> Any:
    """Ejecuta `call`; si tarda más de `hedge_seconds` lanza una segunda idéntica y
    devuelve la primera que termine bien (si una falla espera a la otra)."""
    if hedge_seconds <= 0:
        return call()
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gemini-hedge")
    try:
        first = executor.submit(call)
        done, _ = wait([first], timeout=hedge_seconds)
        if done:
            return first.result()
        logger.info("Gemini tarda más de %.1fs: se lanza una petición de refuerzo", hedge_seconds)
        second = executor.submit(call)
        names = {first: "primera", second: "refuerzo"}
        pending = {first, second}
        last_exc: BaseException | None = None
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    result = future.result()
                except Exception as exc:  # la otra aún puede salvar la llamada
                    last_exc = exc
                    continue
                logger.info("Gemini: gana la petición %s", names[future])
                return result
        assert last_exc is not None
        raise last_exc
    finally:
        executor.shutdown(wait=False)  # la perdedora termina en segundo plano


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
    response = _generate(model or settings.gemini_model, [prompt, *parts], types, response_schema)
    if not response.text or not response.text.strip():
        raise ValueError("Gemini devolvió una respuesta vacía")
    return response.text


def describe_video(data: bytes, prompt: str, *, model: str | None = None,
                   response_schema: dict[str, Any] | None = None, hedge_seconds: float | None = None) -> str:
    """Envía un clip mp4 (en línea, sin audio) y un prompt a Gemini; devuelve el texto (JSON si hay schema).

    `hedge_seconds` (None = el de los ajustes; 0 = sin refuerzo) permite desactivar el refuerzo en las
    llamadas largas por naturaleza (la pasada de historia), que si no se duplicarían siempre.
    """
    from google.genai import types

    if not data:
        raise ValueError("Clip de vídeo vacío")
    response = _generate(model or settings.gemini_model,
                         [types.Part.from_bytes(data=data, mime_type="video/mp4"), prompt], types,
                         response_schema, hedge_seconds)
    if not response.text or not response.text.strip():
        raise ValueError("Gemini devolvió una respuesta vacía")
    return response.text
