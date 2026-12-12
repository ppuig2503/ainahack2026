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

## Qué es

Descriu recibe un vídeo, encuentra los silencios entre diálogos, decide si merece la pena
describir lo que se ve y, si es así, locuta una frase en catalán sin pisar la voz original.
Todo el texto en catalán lo generan modelos de AINA; la visión usa un modelo externo.

## Arquitectura

```
vídeo ─► ingest.py ─► gaps.py ─► vision.py ─► decide.py ─► write.py ─► tts.py ─► manifest.json ─► frontend/
```

Pasos (en `backend/app/pipeline/`):

1. `ingest.py`: ffmpeg extrae el audio a 16 kHz mono y PySceneDetect detecta los planos (*shots*).
2. `gaps.py`: Silero-VAD marca la voz y devuelve los huecos sin voz de al menos `MIN_GAP_SECONDS` (2,0 s).
3. `vision.py`: extrae fotogramas del hueco y del plano anterior y pide a Gemini una descripción
   objetiva más el texto en pantalla, solo el que es prominente.
4. `decide.py`: CatDecide-1 (AINA) responde 4 preguntas (`aporta`, `importancia`, `tipo`, `pausa`) y unas
   reglas propias deciden si se describe, si se marca para revisión y si se usa modo pausa.
5. `write.py`: ALIA-40B redacta una frase en catalán dentro del presupuesto de palabras del hueco
   (`WORDS_PER_SECOND` = 2,77). El texto en pantalla se lee literalmente; si el diálogo lo menciona
   pero no se lee, se omite la descripción.
6. `tts.py`: Matxa sintetiza la voz, recorta silencios y mide la duración; si no cabe sube el speed
   (máximo 1,2) y, si aun así no cabe, acorta el texto. Los números se pasan a palabras con num2words.
7. `orchestrator.py`: `POST /process` encadena los pasos, guarda el resultado en caché
   (`data/cache/<video_id>/`) y paraleliza visión y redacción/voz con `MAX_CONCURRENCY`; `decide` va en
   serie porque cada hueco necesita la descripción previa.
8. `frontend/`: reproductor web accesible. Atenúa el vídeo al 25 % (*ducking*) durante la descripción,
   ofrece modo pausa (extendido), pista WebVTT con las descripciones y atajos de teclado
   (`d` activar/desactivar AD, `e` modo extendido, `r` repetir la última, `k`/espacio play/pausa,
   `j`/`l` -5 s/+5 s, `m` silenciar, `f` pantalla completa).

### Contrato del manifiesto

Definido en `backend/app/schemas.py`. `POST /process` devuelve un `Manifest`:

```json
{ "video_id": "merli", "duration": 57.0,
  "segments": [
    { "kind": "ad", "start": 53.8, "end": 56.7,
      "text": {"ca": "Una noia obre la porta del taller i encén el llum."},
      "audio_url": "/media/merli/ad1.wav", "confidence": 0.93,
      "review": false, "mode": "duck" } ] }
```

- `mode`: `"duck"` (atenuar el vídeo) o `"pause"` (pausar, locutar y reanudar).
- `review`: la decisión de CatDecide era dudosa y conviene revisar la frase.
- Los segmentos están ordenados por `start`, no se solapan y terminan antes del final del vídeo.

## Modelos

### Modelos de AINA (Descriu)

| Modelo | Rol en Descriu |
|---|---|
| `alia-40b` | Redacta la frase de audiodescripción en catalán |
| `catdecide-1` | Decide si describir, su importancia y si usar modo pausa |
| `matxa-tts-ca` | Sintetiza la voz en catalán (voz 2) |
| `whisper-large-v3-ca` | Transcripción opcional como contexto (en castellano aún no es utilizable) |

### Modelos y herramientas externos

| Componente | Rol en Descriu | Licencia |
|---|---|---|
| Gemini 3.8 Flash (Google, API externa) | Visión: describe fotogramas y extrae el texto prominente en pantalla | Propietaria (API de Google, términos de Gemini API) |
| ffmpeg | Extracción de audio y fotogramas | LGPL-2.1+ (GPL según la compilación) |
| PySceneDetect | Detección de planos | BSD-3-Clause |
| Silero-VAD | Detección de voz y huecos | MIT |
| num2words | Números a palabras antes de sintetizar | LGPL |


## Puesta en marcha

Desde un clon limpio, en macOS:

```bash
brew install ffmpeg
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env     # y rellena las claves
.venv/bin/uvicorn backend.app.main:app --port 8000
```

Abre <http://localhost:8000>.

Claves en `.env` (nunca se suben a Git):

- `AINA_API_KEY` (o `HELMCODE_API_KEY`, el nombre de la guía oficial): obligatoria para alia-40b, catdecide-1, matxa-tts-ca y whisper.
- `GEMINI_API_KEY`: obligatoria para la visión.

### Preprocesar vídeos para usar el reproductor sin red

El reproductor lee el manifiesto de la caché (`data/cache/`). Para dejarlo preparado antes de la demo:

```bash
.venv/bin/python -m backend.app.pipeline.orchestrator data/videos/merli.mp4
.venv/bin/python -m backend.app.pipeline.orchestrator data/videos/plats_bruts.mp4
```

(`--force` ignora la caché; `--offline` usa simulaciones sin APIs.) También sirve el botón de
procesar del reproductor, que llama a `POST /process`. `scripts/benchmark.py` hace lo mismo y además mide latencias
(y reescribe `docs/latencias.md`).

### Tests

`pytest` no está en `requirements.txt`:

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q tests
```

### Vídeos de demo

Fuentes, autoría y licencias de cada clip en [`data/videos/README.md`](data/videos/README.md).
Los clips de YouTube son solo para pruebas internas.

## Resultados

- [`docs/latencias.md`](docs/latencias.md) (T16): con las APIs reales, merli tarda 14 s y plats_bruts 31 s;
  los 3 vídeos medidos quedaron por debajo de 90 s y la lectura desde caché tarda ≈ 1 ms.
  `pa_negre` se midió pero se retiró después del conjunto de demo.
- [`docs/calibracion.md`](docs/calibracion.md) (T17): `MIN_GAP_SECONDS` se queda en 2,0 s; con umbrales más
  bajos las descripciones se solapan con el diálogo. Aun con 2,0 s hay solapes o recortes cuando el audio
  no cabe en el hueco. El modo pausa aparece aproximadamente 1 vez por minuto.

## Decisiones y límites conocidos

- El `decided` propio de CatDecide es demasiado estricto: usamos umbrales propios,
  `DECIDE_MIN_CONFIDENCE` = 0,8 y `DECIDE_PAUSE_MIN_CONFIDENCE` = 0,6.
- Solo la certeza de `aporta` dispara la revisión (`review`).
- El texto en pantalla se lee literalmente.
- Preferimos el silencio a la invención: si no hay certeza, no se describe.
- CatDecide se ejecuta en serie para que cada hueco reciba la descripción previa correcta.
- La salida de Gemini varía entre ejecuciones.
- La API de AINA a veces es lenta o inestable (ver `AINA_CONNECT_TIMEOUT` y `AINA_MAX_RETRIES`).
- Whisper en castellano mezcla catalán y todavía no sirve como contexto (ver `docs/latencias.md`).

## Herramientas de IA usadas en el desarrollo

- Claude Code (Anthropic): coautor de gran parte de los commits.
- OpenAI Codex: ramas `codex/...` (T5 y T6).

## Fase 2: proyecto final (horas 8 a 24)

Sobre el motor del MVP, se procesan **vídeos de YouTube con voz original en catalán** y se
añade audiodescripción en catalán. Subtítulos, doblaje y traducción quedan fuera del alcance.
La Fase 2 se divide en dos tareas paralelas y una de integración:

- **A. Plugin de Chrome accesible** para personas ciegas: teclado, lector de pantalla y anuncios en catalán.
- **B. Audiodescripción en streaming**: el servidor obtiene el vídeo de YouTube y lo procesa por trozos, por delante del reproductor, con caché y saltos.
- **C. Integración** del plugin con el streaming y demo final.

A y B se unen por el [contrato del streaming](docs/fase-2-contrato.md). El detalle de las
tareas y sus criterios de aceptación está en `docs/Descriu - fase 2 redefinida.pdf`.

### Fase 2: arrancar la demo (backend + extensión)

1. **Backend** en el puerto 8000, con las claves en `.env` (la extensión solo tiene permiso para `localhost:8000`):

   ```bash
   YT_ALLOWLIST='*' .venv/bin/uvicorn backend.app.main:app --port 8000
   ```

   `YT_ALLOWLIST='*'` admite cualquier vídeo de YouTube de hasta 10 minutos (`YT_MAX_SECONDS=600`), solo para la demo
   local; sin él, pon los ids permitidos separados por comas. `STREAM_OFFLINE=1` usa pasos simulados sin red ni claves.
2. **Extensión**: en Chrome 116 o posterior, `chrome://extensions` → **Modo de desarrollador** → **Cargar descomprimida** → carpeta `extension/`.
3. **Calienta la caché** del vídeo de la demo (Gemini tarda de 5 a 200 s por hueco):
   `.venv/bin/python scripts/stream_client.py --source youtube --id <videoId> --speed 0.01 --quiet --max-seconds 900`.
4. Abre `https://www.youtube.com/watch?v=<videoId>` y reproduce. Sin YouTube, la página de prueba sirve un vídeo de
   `data/videos/`: `python extension/mock/mock_server.py --page` y abre `http://localhost:8766/watch?local=merli`.

Atajos: **Alt+Mayús+D** activa o desactiva, **Alt+Mayús+P** alterna atenuación y modo extendido (pausa el vídeo),
**Alt+Mayús+R** repite la última descripción y **Alt+Mayús+S** anuncia el estado. Opciones en el popup de la extensión
([`docs/plugin.md`](docs/plugin.md)). Guion de 3 minutos, medidas reales y limitaciones en
[`docs/demo-fase-2.md`](docs/demo-fase-2.md); diseño del servidor en [`docs/streaming.md`](docs/streaming.md).

Pruebas de la extensión (con los puertos 8000 y 8766 libres, es decir, con el backend parado): `cd extension && npm test`.
Incluye `tests/integration.spec.js`, que arranca el backend real en modo offline con un vídeo local.

Limitaciones: sin caché la primera descripción puede tardar minutos; los vídeos con mucho diálogo tienen pocos huecos de
≥ 2 s; Whisper está desactivado en streaming (`STREAM_TRANSCRIBE=1`); durante los anuncios de YouTube no se locuta.

## Documentación

En [`docs/`](docs/):

- `Descriu - AINA Hack 2026.pdf`: propuesta técnica completa.
- `Descriu - propuesta por fases AINA Hack 2026.pdf`: plan por fases (MVP y proyecto final).
- `Descriu - fase 2 redefinida.pdf`: tareas A, B y C de la fase 2, que prevalecen sobre la propuesta histórica para esta fase.
- `fase-2-contrato.md`: contrato del WebSocket entre el plugin y el backend.
- `plugin.md`, `streaming.md` y `demo-fase-2.md`: extensión, servidor de streaming y demo de la fase 2.
- `Descriu - tareas Fase 1 (MVP).pdf`: desglose de tareas del MVP.
- `latencias.md`: medición de voz, prueba de Whisper y latencias del pipeline (T6, T16).
- `calibracion.md`: calibración del umbral de hueco (T17).
- `aina-hack-2026-guia-models.html`: guía oficial de modelos y API del hackathon.
- `Reptes-i-recomanacions-AinaHack2026.pdf`: retos y recomendaciones del hackathon.
