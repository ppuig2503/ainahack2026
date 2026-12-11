"""Cliente de la API de AINA (compatible con el SDK de OpenAI).

Modelos: alia-40b (redacción), catdecide-1 (decisión, /systemone),
matxa-tts-ca (voz), whisper-large-v3-ca (transcripción) y salamandra-ta-7b
(traducción, Fase 2).

Las llamadas siguen la guía del hackathon:
`enable_thinking: false` en ALIA, /systemone con requests, Matxa con voz de
"0" a "7", Whisper sin verbose_json, timeout=180 y max_retries=3.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from openai import OpenAI, Timeout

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
        timeout=Timeout(settings.aina_timeout, connect=settings.aina_connect_timeout),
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
    probabilities: NotRequired[dict[str, float]]
    within_one: NotRequired[float]  # En respuestas de tipo score, si el servidor lo devuelve.
    threshold: NotRequired[float]


# --- Funciones de los modelos ----------------------------------------------

def chat(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 1024,
    thinking: bool = False,
) -> str:
    """ALIA-40B por /chat/completions. Devuelve message.content."""
    response = get_client().chat.completions.create(
        model=model or settings.aina_llm_model, messages=messages,
        temperature=temperature, max_tokens=max_tokens,
        extra_body={"chat_template_kwargs": {"enable_thinking": thinking}},
    )
    content = response.choices[0].message.content
    if not content or not content.strip():
        raise ValueError("ALIA devolvió una respuesta vacía")
    return content


def decide(
    state: str,
    questions: dict[str, DecideQuestion],
    *,
    model: str | None = None,
) -> dict[str, DecideAnswer]:
    """CatDecide-1 por POST {base_url}/systemone (sin temperature ni max_tokens)."""
    retry = Retry(total=settings.aina_max_retries, backoff_factor=0.5,
                  status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods={"POST"})
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        session.mount("http://", HTTPAdapter(max_retries=retry))
        response = session.post(
            f"{settings.aina_base_url}/systemone", headers=auth_headers(),
            json={"model": model or settings.aina_decide_model,
                  "state": state, "questions": questions},
            timeout=(settings.aina_connect_timeout, settings.aina_timeout),
        )
        if response.status_code != 404:
            response.raise_for_status()
            return response.json()["answers"]

    # El gateway del hackathon ofrece CatDecide en chat/completions: al recibir
    # el objeto JSON como texto devuelve el objeto calibrado completo en content.
    # Solo usar esta vía cuando falta la ruta; no ocultar errores de autorización.
    result = get_client().chat.completions.create(
        model=model or settings.aina_decide_model,
        messages=[{"role": "user", "content": json.dumps(
            {"model": model or settings.aina_decide_model,
             "state": state, "questions": questions}, ensure_ascii=False,
        )}],
    )
    content = result.choices[0].message.content
    if not content:
        raise ValueError("CatDecide devolvió una respuesta vacía")
    data = json.loads(content)
    if data.get("provider") != "catdecide" or data.get("spec") != "ca-codes-v1":
        raise ValueError("La respuesta de CatDecide no identifica la lectura calibrada esperada")
    answers = data["answers"]
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise ValueError("CatDecide no devolvió todas las respuestas solicitadas")
    for answer in answers.values():
        if not isinstance(answer, dict) or not all(k in answer for k in ("choice", "confidence", "decided")):
            raise ValueError("CatDecide devolvió una respuesta incompleta")
    return answers


def tts(
    text: str,
    *,
    voice: str | None = None,
    speed: float = 1.0,
    response_format: Literal["wav", "mp3"] = "wav",
    model: str | None = None,
) -> bytes:
    """Matxa por /audio/speech. Devuelve los bytes del audio."""
    selected_voice = voice if voice is not None else settings.aina_tts_voice
    if selected_voice not in {str(n) for n in range(8)}:
        raise ValueError('La voz de Matxa debe ser una cadena entre "0" y "7"')
    response = get_client().audio.speech.create(
        model=model or settings.aina_tts_model, voice=selected_voice, input=text,
        speed=speed, response_format=response_format,
    )
    return response.content


def transcribe(
    audio_path: Path,
    *,
    language: str = "ca",
    model: str | None = None,
) -> str:
    """Whisper por /audio/transcriptions (formato json por defecto). Devuelve el texto."""
    with Path(audio_path).open("rb") as audio:
        response = get_client().audio.transcriptions.create(
            model=model or settings.aina_asr_model, file=audio, language=language,
        )
    if not response.text or not response.text.strip():
        raise ValueError("Whisper devolvió una transcripción vacía")
    return response.text


def translate(
    text: str,
    source: Literal["ca", "es", "en"],
    target: Literal["ca", "es", "en"],
    *,
    model: str | None = None,
) -> str:
    """SalamandraTA (Fase 2) con el formato de prompt fijo de la guía."""
    raise NotImplementedError("Fase 2: implementar translate() con salamandra-ta-7b")
