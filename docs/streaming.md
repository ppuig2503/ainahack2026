# Descriu · Fase 2 · Audiodescripción en streaming (bloque B)

Backend del WebSocket `ws://localhost:8000/ws/stream` descrito en [`fase-2-contrato.md`](fase-2-contrato.md) (protocolo 1). A partir de un vídeo de YouTube o de uno local, procesa la audiodescripción por trozos de 30 s por delante de la posición del reproductor y envía los segmentos a medida que están listos.

## Diseño

```
hello ─► sources.resolve ─► chunks.prepare ─► scheduler (1 por vídeo) ─► chunks.process_chunk ─► segment
            (B1)              (B2, 1 vez)          (B3)                     (B2, pipeline fase 1)     (B4)
```

| Pieza | Archivo | Qué hace |
| --- | --- | --- |
| Fuente | `backend/app/sources.py` | `{source, id}` → MP4 local. `local`: `data/videos/<id>.mp4`. `youtube`: valida el id, comprueba `YT_ALLOWLIST` **antes** de llamar a yt-dlp, lee duración y título, rechaza lo que supera `YT_MAX_SECONDS` y descarga una sola vez (aunque lo pidan varios clientes) a `CACHE_DIR/yt/<id>.mp4`, en vídeo H.264 ≤360p + audio m4a unidos por ffmpeg. Errores tipados → `video_not_allowed`, `video_too_long`, `video_unavailable`. |
| Trozos | `backend/app/chunks.py` | `prepare`: ingesta + planos + VAD una sola vez por vídeo (unos 4 s para 3 min), en caché (`prepared.json`). Cada hueco pertenece al trozo donde **empieza**, así no hay duplicados en las fronteras. `process_chunk` procesa los huecos del trozo con `orchestrator.process_gaps` (el pipeline de la fase 1: Gemini → CatDecide-1 → ALIA-40B → Matxa) y coloca los segmentos de forma determinista: el final se recorta al siguiente hueco del vídeo entero, así que el resultado no depende del orden de los trozos. Un resto final de menos de 0,5 s se une al último trozo. |
| Caché | `CACHE_DIR/<video_id>/` | `chunks/<n>.json` (estado `done`/`failed`, segmentos, tiempos) y `ad-<start>.wav`. Válida mientras coincidan la huella del vídeo, `min_gap`, los pasos simulados, la versión del pipeline, `CHUNK_SECONDS` y si hubo contexto de Whisper. Un trozo fallido se reintenta sin tocar los demás. |
| Planificador | `backend/app/scheduler.py` | Uno por vídeo, compartido por todos sus clientes. `STREAM_WORKERS` trozos a la vez y un semáforo de `MAX_CONCURRENCY` para las llamadas a modelos de todos ellos. Cada worker elige su trozo al empezar: primero los pendientes por delante del foco (el cliente que hizo el último `seek` o, si no, el más adelantado), desde el trozo que contiene el foco; después los ya pasados. Un `seek` despierta a los workers al instante; los trozos en curso terminan y se guardan. Al alcanzar `BUFFER_TARGET` sigue hasta el final del vídeo. |
| WebSocket | `backend/app/stream.py` | Valida mensajes, `status` `fetching` → `ready` → `status` `processing` mientras prepara → segmentos en caché (los de desde la posición primero) → segmentos nuevos una sola vez por conexión, `status` en cada cambio, tras cada `seek` y cada 3 s mientras procesa, `chunk_failed` y `complete`. Nunca envía claves, rutas del disco ni trazas. |

## Variables de entorno (`.env`)

| Variable | Por defecto | Qué hace |
| --- | --- | --- |
| `YT_ALLOWLIST` | vacío (ninguno) | Ids de YouTube que se pueden descargar, separados por comas. Solo vídeos propios o con licencia abierta. `*` permite **cualquier** vídeo (ver aviso). |
| `YT_MAX_SECONDS` | 600 | Duración máxima de un vídeo de YouTube; se aplica también con `*`. |
| `CHUNK_SECONDS` | 30 | Tamaño de trozo. |
| `BUFFER_TARGET` | 60 | Segundos listos por delante para el estado `ready`. |
| `STREAM_WORKERS` | 2 | Trozos que se procesan a la vez por vídeo. |
| `STREAM_OFFLINE` | 0 | 1 = pasos totalmente simulados, sin red ni claves (para probar). |
| `STREAM_TRANSCRIBE` | 0 | 1 = transcribir el vídeo entero con Whisper como contexto de la visión. Retrasa el arranque entre 20 y 100 s (medido), por eso viene desactivado. |
| `MAX_CONCURRENCY` | 4 | Llamadas a modelos simultáneas (compartido con la fase 1). |

> **Aviso sobre `YT_ALLOWLIST=*`.** Pensado solo para la demo en el portátil. Cada vídeo dispara llamadas de pago a Gemini y a AINA (un vídeo largo cuesta y tarda), descargar vídeos de YouTube choca con sus condiciones de uso y, si el servidor queda expuesto, cualquiera podría usarlo para procesar vídeos. Si el servidor se publica, vuelve a una lista cerrada.

## Cómo arrancar y probar

```bash
source .venv/bin/activate
uvicorn backend.app.main:app --port 8000                  # modelos reales (claves en .env)
STREAM_OFFLINE=1 uvicorn backend.app.main:app --port 8000 # sin red ni claves
```

Cliente de prueba que hace de reproductor (avanza a la velocidad indicada, envía `position` cada segundo y mide):

```bash
python scripts/stream_client.py --source local --id merli
python scripts/stream_client.py --source local --id largo --seek-at 15:110 --drop-at 40
python scripts/stream_client.py --source youtube --id <videoId> --speed 2 --json
```

Opciones: `--url`, `--source`, `--id`, `--start`, `--speed`, `--seek-at T:POS` (repetible; T en segundos de reloj desde `ready`), `--drop-at T` (corta y reconecta con espera 1, 2, 4… 30 s), `--max-seconds`, `--json`, `--quiet`. Al final imprime: tiempo hasta `ready` y hasta el primer segmento, segmentos únicos, a tiempo / tarde / saltados por un seek / obsoletos, duplicados en la misma conexión (sería un fallo), reenviados tras reconectar (esperado: el servidor vuelve a mandar la caché y el cliente los descarta por `id`), esperas con `buffer_ahead` < 10 s, errores y reconexiones.

Tests (sin red ni claves): `pytest` (115 tests; los del streaming son `tests/test_sources.py`, `test_chunks.py`, `test_scheduler.py` y `test_stream.py`). `test_chunks.py` genera un vídeo de unos 2,5 min concatenando los de demo en un directorio temporal.

Para un vídeo local largo de prueba, concaténalo fuera del repo y apunta `VIDEOS_DIR` a esa carpeta:

```bash
ffmpeg -i data/videos/merli.mp4 -i data/videos/plats_bruts.mp4 -i data/videos/merli.mp4 \
  -filter_complex "[0:v]scale=320:-2,setsar=1[v0];[1:v]scale=320:-2,setsar=1[v1];[2:v]scale=320:-2,setsar=1[v2];[v0][0:a][v1][1:a][v2][2:a]concat=n=3:v=1:a=1[v][a]" \
  -map "[v]" -map "[a]" -preset ultrafast /tmp/videos/largo.mp4
```

## Medidas

### Modo `offline` (pasos simulados)

Vídeo `largo` (172 s, 6 trozos), servidor local, `--speed 4`: `ready` en 0,14 s, primer segmento 4,1 s después de `ready`, 5/5 segmentos a tiempo, 0 duplicados, `complete` recibido. Con `--seek-at 3:100 --drop-at 6`: 1 reconexión, 0 errores, 0 duplicados en la misma conexión, `complete` recibido.

### Modelos reales (11–12 de diciembre de 2026)

Vídeos: `hem_de_parlar` (180 s, «Hem de parlar», La família del Super3, copia local en `data/videos/`, 5 huecos de ≥ 2 s porque casi todo es diálogo) y `largo` (172 s, merli + plats_bruts + merli, 5 huecos). `source: local`: la descarga desde YouTube se probó aparte (B1: Big Buck Bunny, CC BY, 635 s, 29 MB en 14,5 s), pero estos dos vídeos no están en ninguna lista permitida y la medida no depende del origen del MP4. Reproductor a 1x.

**Arranque (preparación una vez por vídeo)**

| Etapa | hem_de_parlar | largo |
| --- | --- | --- |
| Ingesta (ffmpeg + PySceneDetect) | 1,7–1,8 s | 1,4 s |
| Huecos (Silero-VAD) | 2,0–2,3 s | 0,8 s |
| Whisper del vídeo entero (solo con `STREAM_TRANSCRIBE=1`) | 22,6 s | 100,4 s (2 timeouts) |

**Trozos (por trozo y etapa, en segundos; suma de los huecos del trozo)**

| Ejecución | Trozo | Huecos | Total | Visión | Decisión | Redacción | Voz |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 (23:56, con Whisper) | hem_de_parlar 0 | 1 | 9,0 | 4,6 | 1,1 | 1,5 | 1,5 |
| 1 | hem_de_parlar 4 | 2 | 72,7 | 71,1 | 1,7 | 5,2 | 6,1 |
| 1 | hem_de_parlar 5 | 2 | 78,1 | 77,9 | 1,9 | 3,2 | 2,2 |
| 2 (00:13, sin Whisper) | hem_de_parlar 0 | 1 | 95,1 | 82,7 | 9,7 | 1,4 | 1,0 |
| 2 | hem_de_parlar 4 | 2 | > 190 (visión 198 s en un hueco) | | | | |
| 3 (00:16, sin Whisper) | largo 1 | 1 | 48,7 | 6,1 | 40,4 | 1,5 | 0,7 |
| 3 | largo 5 | 1 | 14,0 | 6,5 | 7,5 | – (no se describe) | – |
| 3 | largo 2 | 1 | > 80 (visión 160 s) | | | | |

Los trozos sin huecos (diálogo continuo) se completan al instante.

**Lo que ve el reproductor**

| Ejecución | `ready` | Primer segmento tras `ready` | Segmentos | A tiempo | Esperas con buffer < 10 s | Notas |
| --- | --- | --- | --- | --- | --- | --- |
| 1: hem_de_parlar, 1x | 0,13 s | 33,6 s | 5 | 4 (80 %); el de 0,00 s llega tarde | 1 (33,7 s, al inicio) | Todo procesado en unos 110 s de reloj para 180 s de vídeo. |
| 2: hem_de_parlar, 1x | 0,09 s | 98,8 s | 1 de 5 antes del final | 0 | 2 (102 s) | Gemini tardó 80–200 s por hueco a esa hora. |
| Reconexión a la caché (posición 100) | 0,15 s | 0,003 s | todos los en caché | – | – | Cero trabajo nuevo; igual en `test_segundo_cliente_y_reconexion`. |
| 3: largo, seek a 110 s a los 15 s, corte a los 40 s | 0,10 s | 51,0 s | 1 (saltado por el seek) | – | 3 (63,7 s) | Reconexión correcta, 0 duplicados. Los 2 workers estaban ocupados con los trozos 1 y 2 al saltar, así que el trozo del salto no pudo empezar hasta 48,7 s después; para entonces la posición iba por 145 s y el planificador eligió 4 y 5, como debe. |

## Limitaciones

- **Los modelos son más lentos que el vídeo.** Gemini tarda de 5 a 200 s por hueco según la hora (la fase 1 medía 12–105 s) y CatDecide-1 de 1 a 48 s. Un trozo de 30 s puede tardar más de 30 s, así que con el vídeo recién abierto el buffer de 60 s no se alcanza al principio y algún segmento llega tarde. La segunda visualización, o cualquier otro cliente del mismo vídeo, recibe todo al instante desde la caché. Para la demo conviene abrir el vídeo un par de minutos antes (o pasar una vez `stream_client.py --speed 8`) para calentar la caché.
- **Un `seek` no interrumpe trabajo.** Los trozos en curso terminan; si los `STREAM_WORKERS` están ocupados, el trozo del salto espera a que uno quede libre. Subir `STREAM_WORKERS` (por ejemplo a `MAX_CONCURRENCY`) ayuda en vídeos con pocos huecos por trozo, porque las llamadas a modelos siguen limitadas por el semáforo, pero hace que más trozos queden «comprometidos» antes de un salto.
- **El primer hueco casi siempre llega tarde** si empieza en los primeros segundos: ningún sistema por delante puede tenerlo antes de que pase el tiempo de ingesta + modelos. El cliente no lo reproduce si llega después de `start + 1 s` (contrato).
- **Contexto de Whisper desactivado.** Sin la transcripción, la visión no conoce el diálogo; se puede activar con `STREAM_TRANSCRIBE=1` a cambio de 20–100 s de arranque.
- **Un planificador por proceso.** El registro vive en memoria: con varios procesos de uvicorn cada uno tendría el suyo (la caché en disco sí es compartida).
- **`--offline` de la fase 1** (`POST /process`) sigue llamando a ALIA y Matxa reales porque `write.py` y `tts.py` ya existen; el streaming usa `offline_steps()`, totalmente simulado.
- Los audios de cada trozo se escriben en `CACHE_DIR/<video_id>/ad-<start>.wav` y no se borran solos.

## Arrancada progressiva del reproductor web

`frontend/` usa este mismo WebSocket (`source: "local"`) y deja `POST /process` solo como reserva si no se puede conectar antes de `ready`. `frontend/startbuffer.js` calcula el colchón necesario antes de reproducir: con `r` = segundos de vídeo listos por segundo real, `B = max(30 s, (duración - posición) * (1 - r) + 10 s)` si `r < 1` y solo el primer trozo si `r >= 1`. Si aun así la posición llega a un tramo sin descripciones, el vídeo se pausa y continúa solo. Pruebas: `node --test frontend/startbuffer.test.js` (también desde pytest).

En streaming la pasada de historia usa bloques de `STORY_BLOCK_SECONDS` (`progressive=True`): el trozo 0 solo espera al primer bloque y los demás se calculan en segundo plano.
