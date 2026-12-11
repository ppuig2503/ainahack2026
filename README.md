# Descriu

**Audiodescripción y doblaje en catalán para vídeos, con los modelos de AINA.**
Proyecto para el Repte 1 del AINA Hack 2026 (*eines d'IA per a la creació de continguts en català*).

La mayoría de vídeos en internet están en castellano o inglés y casi ninguno tiene
audiodescripción, la narración de lo que pasa en pantalla que permite a las personas ciegas
o con baja visión seguir un vídeo. Descriu la genera automáticamente en catalán y la coloca
en los silencios entre diálogos.

## Fase 1: MVP (horas 0 a 8)

Un **reproductor web de vídeos de menos de 1 minuto** que reproduce el vídeo con una pista de
**audiodescripción en catalán** generada automáticamente. Al llegar cada descripción, el
volumen del vídeo baja (*ducking*), suena la voz y se restaura.

### Pipeline

```
vídeo ──ffmpeg──► audio 16 kHz mono ──Silero-VAD──► huecos sin voz (≥ 2 s)
   │                                                     │
   └──► fotogramas del plano (2-3 por hueco) ◄───────────┘
                     │
                     ▼
         Gemini 3.8 Flash (visión)      describe objetivamente lo que cambia en pantalla
                     │
                     ▼
         catdecide-1 (AINA)             ¿aporta información nueva? ¿importancia? → describir o no
                     │
                     ▼
         alia-40b (AINA)                redacta la frase en catalán ajustada a la duración del hueco
                     │                  (≈ 2,5 palabras/s; presente, 3.ª persona, sin interpretar)
                     ▼
         matxa-tts-ca (AINA)            sintetiza la voz; si no cabe, sube speed o se acorta el texto
                     │
                     ▼
         reproductor web                ducking del audio original + reproducción de la descripción
```

Cada audiodescripción viaja al cliente como un segmento:

```json
{ "kind": "ad", "start": 91.0, "end": 94.1,
  "text": {"ca": "Una noia obre la porta del taller i encén el llum."},
  "audio_url": "/ad/ad7.mp3", "confidence": 0.93, "review": false }
```

## Fase 2: proyecto final (horas 8 a 24)

Sobre el mismo motor se añade:

- **Doblaje** castellano/inglés → catalán: whisper-large-v3-ca → salamandra-ta-7b → alia-40b (ajuste de longitud) → matxa-tts-ca.
- **Subtítulos en catalán** como salida adicional (y WebVTT de descripciones).
- **Streaming por delante del reproductor** vía WebSocket, con la misma lógica que el futuro plugin de Chrome.

## Modelos

| Modelo | Origen | Papel |
|---|---|---|
| `gemini-3.8-flash` | Google (externo) | Visión: describe los fotogramas |
| `catdecide-1` | AINA | Decide si un hueco merece descripción (`/systemone`) |
| `alia-40b` | AINA | Redacta la audiodescripción en catalán |
| `matxa-tts-ca` | AINA | Voz sintética en catalán (voces `"0"` a `"7"`) |
| `whisper-large-v3-ca` | AINA | Transcripción (contexto en F1, doblaje en F2) |
| `salamandra-ta-7b` | AINA | Traducción es/en → ca (F2) |

Todos los modelos de AINA se llaman a través de `https://hackathon-api.applied-intelligence.bsc.es/v1` (compatible con el SDK de OpenAI).
La clave de AINA vive solo en el servidor.

## Puesta en marcha

Requisitos: Python 3.11+ y `ffmpeg` en el sistema (`brew install ffmpeg`).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # y rellena AINA_API_KEY y GEMINI_API_KEY
```

Arrancar el backend (sirve también el frontend estático en `/`):

```bash
uvicorn backend.app.main:app --reload
curl localhost:8000/health
python scripts/validate_manifest.py   # valida frontend/mock/manifest.json contra el contrato
```

El contrato del segmento y del manifiesto está en `backend/app/schemas.py` (`Segment`, `Manifest`);
no se cambia sin avisar a todo el equipo.

## Documentación

En [`docs/`](docs/):

- `Descriu - AINA Hack 2026.pdf`: propuesta técnica completa.
- `Descriu - propuesta por fases AINA Hack 2026.pdf`: plan por fases (MVP y proyecto final).
- `Descriu - tareas Fase 1 (MVP).pdf`: desglose de tareas del MVP.
- `aina-hack-2026-guia-models.html`: guía oficial de modelos y API del hackathon.
- `Reptes-i-recomanacions-AinaHack2026.pdf`: retos y recomendaciones del hackathon.
