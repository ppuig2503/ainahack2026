# Descriu · Fase 2 · Contrato del streaming (protocolo 1)

Este contrato une las dos tareas paralelas de la fase 2: **A**, el plugin de Chrome accesible, y **B**, la audiodescripción en streaming. Está congelado mientras A y B se trabajan. Si una sesión encuentra un hueco, lo anota en su issue como «Propuesta de cambio de contrato» y se resuelve en la tarea de integración **C**.

## Conexión

| Elemento | Valor |
| --- | --- |
| URL base del backend | `http://localhost:8000` (configurable en el plugin) |
| WebSocket | `ws://localhost:8000/ws/stream`, una conexión por pestaña y vídeo |
| Formato | JSON UTF-8, un objeto por mensaje, campo `type` obligatorio |
| Versión | `protocol: 1` en `hello` y `ready` |
| Audio | `audio_url` es una ruta relativa (`/media/...`); el cliente la resuelve contra la URL base |
| Salud | `GET /health` devuelve `{"status": "ok", ...}` |

El cliente envía su posición; el servidor procesa por delante de ella y envía segmentos. El cliente no procesa nada.

## Identidades

- `source`: `"youtube"` o `"local"`. `"local"` son los vídeos de `data/videos/` y sirve para pruebas sin red; también resuelve los vídeos subidos desde el estudio (`<cache>/uploads/<id>.mp4`).
- `id`: el `videoId` de YouTube (11 caracteres) o el nombre del vídeo local sin extensión.
- `video_id` del servidor: `yt-<videoId>` para YouTube y `<id>` para local. Es el prefijo de `/media/<video_id>/`.
- `segment.id`: estable para el mismo vídeo y la misma configuración, único dentro del vídeo. Formato `ad-<start con 2 decimales>`, por ejemplo `ad-91.00`. El cliente descarta un segmento cuyo `id` ya tiene.

## Mensajes del cliente al servidor

### `hello` (primer mensaje, también al reconectar)

```json
{"type": "hello", "protocol": 1,
 "video": {"source": "youtube", "id": "dQw4w9WgXcQ"},
 "position": 0.0, "playing": false, "rate": 1.0}
```

### `position` (cada segundo durante la reproducción y en cada evento)

```json
{"type": "position", "t": 42.3, "playing": true, "rate": 1.0, "reason": "tick"}
```

`reason`: `tick` (como mucho uno por segundo), `seek`, `play`, `pause` o `rate`. Un `seek` se envía en cuanto el reproductor dispara `seeked`.

### `bye` (opcional, al cambiar de vídeo o cerrar)

```json
{"type": "bye"}
```

Para cambiar de vídeo, el cliente envía `bye`, cierra la conexión y abre otra con un `hello` nuevo.

## Mensajes del servidor al cliente

### `ready` (respuesta a `hello`)

```json
{"type": "ready", "protocol": 1, "video_id": "yt-dQw4w9WgXcQ",
 "duration": 183.4, "title": "Títol del vídeo", "chunk_seconds": 30, "buffer_target": 60}
```

`title` puede ser `null`. Justo después, el servidor envía todos los segmentos que ya tiene en caché para ese vídeo, empezando por los más cercanos a `position`.

### `status` (al menos cada 5 s mientras procesa, y en cada cambio de estado)

```json
{"type": "status", "state": "processing", "position": 42.3,
 "buffer_ahead": 18.0, "ready_ranges": [[0, 60], [90, 120]],
 "message": "Preparant les descripcions"}
```

| `state` | Significado |
| --- | --- |
| `fetching` | Obteniendo el vídeo (descarga o lectura local) |
| `processing` | Generando segmentos por delante de la posición |
| `buffering` | `buffer_ahead` es menor de 10 s y el cliente puede avisar al usuario |
| `ready` | Hay al menos `buffer_target` segundos listos por delante |
| `complete` | Todo el vídeo está procesado |

`buffer_ahead`: segundos procesados de forma continua desde `position`. `ready_ranges`: intervalos `[inicio, fin]` ya procesados, ordenados. `message`: frase breve en catalán apta para anunciar con un lector de pantalla.

### `segment`

```json
{"type": "segment", "segment": {
  "id": "ad-91.00", "kind": "ad", "start": 91.0, "end": 94.1,
  "text": {"ca": "Una noia obre la porta del taller i encén el llum."},
  "audio_url": "/media/yt-dQw4w9WgXcQ/ad-91.00.wav",
  "confidence": 0.93, "review": false, "mode": "duck"}}
```

Es el `Segment` de la fase 1 (`backend/app/schemas.py`) con un campo `id` añadido. `mode` es `duck` (atenuar el vídeo al 25 % del volumen del usuario) o `pause` (pausar, locutar y reanudar). Los segmentos pueden llegar en cualquier orden y nunca se solapan entre sí.

### `error`

```json
{"type": "error", "code": "video_not_allowed", "message": "Aquest vídeo no està a la llista permesa",
 "retryable": false, "range": null}
```

| `code` | Cuándo | `retryable` |
| --- | --- | --- |
| `bad_message` | JSON inválido, `type` desconocido o `hello` que no es el primer mensaje | false |
| `unsupported_protocol` | `protocol` distinto de 1 | false |
| `video_not_allowed` | El vídeo no está en la lista permitida | false |
| `video_unavailable` | No se puede obtener (privado, borrado, sin red) | true |
| `video_too_long` | Supera la duración máxima configurada | false |
| `chunk_failed` | Falla un trozo; `range` indica `[inicio, fin]` y el resto sigue | true |
| `internal` | Error inesperado del servidor | true |

`message` está en catalán. Tras un error no reintentable, el servidor cierra la conexión.

### `complete`

```json
{"type": "complete", "segments": 14}
```

## Comportamiento esperado

**Servidor.** Procesa por trozos de `chunk_seconds` ordenados por cercanía por delante de `position`, hasta tener `buffer_target` segundos listos, y luego sigue con el resto. Un `seek` reordena la cola en menos de 1 s. Guarda cada segmento en caché por vídeo: un segundo cliente, o el mismo tras reconectar, recibe al instante lo que ya existe. Nunca envía claves ni rutas del disco.

**Cliente.** Descarta los segmentos repetidos por `id`. Reproduce un segmento cuando la posición entra en `[start, end)` con el vídeo en marcha; no lo reproduce si la posición ya ha pasado de `start + 1 s` al recibirlo. Un `seek` o una pausa cancelan la locución en curso y restauran el volumen. Si se cierra la conexión, reintenta con espera exponencial (1, 2, 4, 8 s, máximo 30 s) y vuelve a enviar `hello` con la posición actual.

## Doble de pruebas

- Tarea A: `extension/mock/` contiene un servidor simulado que cumple este contrato con segmentos fijos y la opción de simular retraso, errores y cortes.
- Tarea B: `scripts/stream_client.py` hace de reproductor (avanza a 1x, salta, se desconecta) y mide si cada segmento llega antes de su `start`.


## Estudio (`/estudi`) y perfiles Breu / Extensa

Los mensajes del WebSocket no cambian. El perfil (`brief` o `extended`) se guarda con el proyecto al subir el vídeo y el servidor lo aplica al procesar, a partir del `videoId`. El nombre del perfil entra en los parámetros de la caché de trozos solo cuando existe, así que las cachés anteriores siguen valiendo.

- Breu: solo atenúa (sin pausas), importancia mínima 2, 3 descripciones por minuto de objetivo y 5 como tope.
- Extensa: permite pausas y micropausas, importancia mínima 1, 6,5 por minuto de objetivo y 10 como tope.

Endpoints REST (`/studio`):

| Método y ruta | Uso |
|---|---|
| `GET /studio/config` | Límites de subida, extensiones y perfiles |
| `POST /studio/upload` | Multipart: `file`, `context` (opcional), `profile`. 413 si pasa el tamaño o la duración, 415 si no es vídeo |
| `GET /studio/projects` | Proyectos subidos |
| `GET /studio/{id}` | Proyecto, zonas de habla, si hay manifiesto editado y si se puede restaurar |
| `GET` / `PUT /studio/{id}/manifest` | Manifiesto editado (aparte de la caché del motor). El primer `PUT` con `initial: true` guarda también el original |
| `POST /studio/{id}/manifest/restore` | Vuelve al original |
| `POST /studio/{id}/synthesize` | Sintetiza un texto con Matxa y dice si cabe (`fits`, `overlap_seconds`, `suggest_pause`) |
| `POST /studio/{id}/exports` | `kind`: `mp4`, `vtt`, `audio` (`audio_format`: `wav` o `mp3`) o `json`. Se cachea por hash del manifiesto |
| `GET /studio/{id}/exports/{name}` | Descarga del fichero generado |
