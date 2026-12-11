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
                     │                  (≈ 2,77 palabras/s; presente, 3.ª persona, sin interpretar)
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

Sobre el motor del MVP, se procesan **vídeos cuya voz original está en catalán**.
Se conserva el audio original y se añade audiodescripción en catalán; el doblaje y la
traducción quedan fuera del alcance actual. La Fase 2 añade:

- **Transcripción y subtítulos en catalán**, sincronizados con los tramos de voz, y WebVTT de descripciones.
- **Procesado por fragmentos y streaming** de segmentos por WebSocket, por delante del reproductor, con caché y gestión de saltos.
- **Reproductor accesible y revisión** de descripciones, con un plugin de Chrome opcional si hay tiempo.

El alcance, los hitos y las fichas detalladas están en [Fase 2](docs/fase-2.md).
Este plan sustituye las partes de la propuesta histórica que planteaban traducción o doblaje.

## Modelos

| Modelo | Origen | Papel |
|---|---|---|
| `gemini-3.8-flash` | Google (externo) | Visión: describe los fotogramas |
| `catdecide-1` | AINA | Decide si un hueco merece descripción (`/systemone`) |
| `alia-40b` | AINA | Redacta la audiodescripción en catalán |
| `matxa-tts-ca` | AINA | Voz sintética en catalán (voces `"0"` a `"7"`) |
| `whisper-large-v3-ca` | AINA | Transcripción en catalán (contexto y subtítulos en F2) |

Todos los modelos de AINA se llaman a través de `https://hackathon-api.applied-intelligence.bsc.es/v1` (compatible con el SDK de OpenAI).
La clave de AINA vive solo en el servidor.

## Puesta en marcha

Requisitos: Python 3.11+ y `ffmpeg` en el sistema (`brew install ffmpeg`).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # y rellena AINA_API_KEY y GEMINI_API_KEY
```

Para verificar los cinco modelos y medir la latencia de cada llamada:

```bash
python scripts/smoke_test.py
```

El script guarda el WAV de Matxa en `data/cache/smoke_test.wav` (o en
`CACHE_DIR`) y lo usa para probar Whisper. Con `--audio ruta/audio.wav` se
puede usar una grabación en catalán independiente; `--output` cambia la ruta
del WAV generado. Cada prueba indica `OK` o `ERROR` y el proceso devuelve un
código distinto de cero si falla alguna. Las pruebas requieren acceso a las
APIs y claves válidas en `.env`.

Para repetir la medición de Matxa con diez frases en cada velocidad:

```bash
python scripts/voice_rate.py --voice 2
```

El detalle se guarda en `CACHE_DIR/voice_rate.json`; las mediciones y la
evaluación inicial de Whisper están en [docs/latencias.md](docs/latencias.md).

CatDecide utiliza `POST /systemone` en `AINA_BASE_URL`, con la misma clave que
los demás modelos de AINA. Si la ruta devuelve 404, el cliente prueba el
adaptador de chat del gateway del hackathon enviando la petición como JSON y
exige una respuesta identificada como `provider: catdecide` y
`spec: ca-codes-v1`, con todas las respuestas solicitadas. Los errores de
autorización u otros errores HTTP no activan esta alternativa. La guía incluida
usa `https://api.helmcode.com/v1`, pero el servidor configurado en este
proyecto es distinto; cambiar `AINA_BASE_URL` afecta a todos los modelos AINA.
La ficha de CatDecide también muestra ejecución local con pesos de acceso
restringido (18 GB); ese ejemplo no especifica la URL ni las credenciales de
la API del hackathon. El cliente conserva `probabilities` y `within_one` cuando
la respuesta del servidor los incluye.

La ficha advierte que CatDecide necesita su propio servidor y su lectura
calibrada: un endpoint `/systemone` genérico de vLLM puede responder sin aplicar
el prompt, los órdenes ni la calibración del modelo. Antes de usar sus valores
de confianza, confirmar con el proveedor que sirve CatDecide con esa lectura;
el servidor de la ficha identifica sus respuestas con `provider: catdecide`
y `spec: ca-codes-v1`. La prueba de conexión no verifica esa calibración.
El mismo adaptador también acepta texto con `Text`, `Pregunta`, `Opcions` o
`Nivells` y devuelve Markdown; el pipeline utiliza la respuesta JSON, que
incluye `decided` y los datos de calibración.
En particular, en preguntas `score`, `choice` es la mediana inferior, no
necesariamente el nivel más probable; `decided` utiliza `within_one` y nunca
es verdadero con menos de cuatro niveles. Para todos los tipos, `decided: false`
no significa que no haya respuesta: señala que no alcanza el umbral calibrado
del 1 % y debe tratarse como caso para revisión.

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
- `fase-2.md`: alcance actualizado y tareas de la fase 2, que prevalecen sobre la propuesta histórica para esta fase.
- `Descriu - tareas Fase 1 (MVP).pdf`: desglose de tareas del MVP.
- `aina-hack-2026-guia-models.html`: guía oficial de modelos y API del hackathon.
- `Reptes-i-recomanacions-AinaHack2026.pdf`: retos y recomendaciones del hackathon.
