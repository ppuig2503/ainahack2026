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

Sobre el motor del MVP, se procesan **vídeos de YouTube con voz original en catalán** y se
añade audiodescripción en catalán. Subtítulos, doblaje y traducción quedan fuera del alcance.
La Fase 2 se divide en dos tareas paralelas y una de integración:

- **A. Plugin de Chrome accesible** para personas ciegas: teclado, lector de pantalla y anuncios en catalán.
- **B. Audiodescripción en streaming**: el servidor obtiene el vídeo de YouTube y lo procesa por trozos, por delante del reproductor, con caché y saltos.
- **C. Integración** del plugin con el streaming y demo final.

A y B se unen por el [contrato del streaming](docs/fase-2-contrato.md). El detalle de las
tareas y sus criterios de aceptación está en `docs/Descriu - fase 2 redefinida.pdf`.

## Documentación

En [`docs/`](docs/):

- `Descriu - AINA Hack 2026.pdf`: propuesta técnica completa.
- `Descriu - propuesta por fases AINA Hack 2026.pdf`: plan por fases (MVP y proyecto final).
- `Descriu - fase 2 redefinida.pdf`: tareas A, B y C de la fase 2, que prevalecen sobre la propuesta histórica para esta fase.
- `fase-2-contrato.md`: contrato del WebSocket entre el plugin y el backend.
- `Descriu - tareas Fase 1 (MVP).pdf`: desglose de tareas del MVP.
- `aina-hack-2026-guia-models.html`: guía oficial de modelos y API del hackathon.
- `Reptes-i-recomanacions-AinaHack2026.pdf`: retos y recomendaciones del hackathon.
