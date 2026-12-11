"""Cliente de la API de AINA (compatible con el SDK de OpenAI).

Modelos: alia-40b (redacción), catdecide-1 (decisión, /systemone),
matxa-tts-ca (voz), whisper-large-v3-ca (transcripción) y salamandra-ta-7b
(traducción, Fase 2).

T4 deja aquí la conexión y las firmas tipadas. La lógica de cada llamada la
implementa T5 (prueba de los modelos) siguiendo la guía del hackathon:
`enable_thinking: false` en ALIA, /systemone con requests, Matxa con voz de
"0" a "7", Whisper sin verbose_json, timeout=180 y max_retries=3.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, TypedDict

from openai import OpenAI

from ..config import settings


class MissingAinaKeyError(RuntimeError):
    """No hay clave de AINA en el entorno (.env)."""


@lru_cache(maxsize=1)
def get_client() -> OpenAI:
    """Cliente OpenAI apuntando a la API de AINA, con la clave de .env."""
    if not settings.has_aina_key:
        raise MissingAinaKeyError("Falta AINA_API_KEY (o HELMCODE_API_KEY) en .env")
    return OpenAI(
        base_url=settings.aina_base_url,
        api_key=settings.aina_api_key,
        timeout=settings.aina_timeout,
        max_retries=settings.aina_max_retries,
    )


def auth_headers() -> dict[str, str]:
    """Cabeceras para llamadas con requests (p. ej. /systemone)."""
    if not settings.has_aina_key:
        raise MissingAinaKeyError("Falta AINA_API_KEY (o HELMCODE_API_KEY) en .env")
    return {"Authorization": f"Bearer {settings.aina_api_key}"}


# --- Tipos de CatDecide-1 ----------------------------------------------------

QuestionType = Literal["choice", "noul", "score"]


class DecideQuestion(TypedDict, total=False):
    type: QuestionType
    instructions: str
    # choice: {id: descripción}; score: lista de niveles de menos a más; noul: sin criteria
    criteria: dict[str, str] | list[str]


class DecideAnswer(TypedDict):
    choice: str
    confidence: float
    decided: bool


# --- Funciones (las implementa T5) ------------------------------------------

def chat(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 1024,
    thinking: bool = False,
) -> str:
    """ALIA-40B por /chat/completions. Devuelve message.content."""
    raise NotImplementedError("T5: implementar chat() con alia-40b")


def decide(
    state: str,
    questions: dict[str, DecideQuestion],
    *,
    model: str | None = None,
) -> dict[str, DecideAnswer]:
    """CatDecide-1 por POST {base_url}/systemone (sin temperature ni max_tokens)."""
    raise NotImplementedError("T5: implementar decide() con catdecide-1")


def tts(
    text: str,
    *,
    voice: str | None = None,
    speed: float = 1.0,
    response_format: Literal["wav", "mp3"] = "wav",
    model: str | None = None,
) -> bytes:
    """Matxa por /audio/speech. Devuelve los bytes del audio."""
    raise NotImplementedError("T5: implementar tts() con matxa-tts-ca")


def transcribe(
    audio_path: Path,
    *,
    language: str = "ca",
    model: str | None = None,
) -> str:
    """Whisper por /audio/transcriptions (formato json por defecto). Devuelve el texto."""
    raise NotImplementedError("T5: implementar transcribe() con whisper-large-v3-ca")


def translate(
    text: str,
    source: Literal["ca", "es", "en"],
    target: Literal["ca", "es", "en"],
    *,
    model: str | None = None,
) -> str:
    """SalamandraTA (Fase 2) con el formato de prompt fijo de la guía."""
    raise NotImplementedError("Fase 2: implementar translate() con salamandra-ta-7b")
