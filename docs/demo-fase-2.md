# Descriu · Fase 2 · Demo (unos 3 minutos)

Extensión de Chrome (bloque A) + audiodescripción en streaming (bloque B), unidas en el
bloque C. Este documento dice cómo prepararla, qué enseñar y qué se ha medido de verdad.

## Antes de la demo (15 minutos antes)

1. Backend real en el puerto 8000, desde la raíz del repo y con las claves en `.env`:

   ```bash
   YT_ALLOWLIST='*' .venv/bin/uvicorn backend.app.main:app --port 8000
   ```

   La extensión solo tiene permiso para `http://localhost:8000`. Comprueba <http://localhost:8000/health>.
2. Carga la extensión: `chrome://extensions` → **Modo de desarrollador** → **Cargar descomprimida** → carpeta `extension/`.
3. **Calienta la caché** de cada vídeo que vayas a enseñar. Gemini tarda de 5 a 200 s por hueco,
   así que sin caché la primera descripción puede tardar minutos. Con caché, todo llega al instante:

   ```bash
   .venv/bin/python scripts/stream_client.py --source youtube --id oAM37DuXX-U --speed 0.01 --quiet --max-seconds 600
   .venv/bin/python scripts/stream_client.py --source youtube --id 5XMczt1MS9Q --speed 0.01 --quiet --max-seconds 900
   ```

   Espera a ver `Complete  sí` en el resumen. La caché queda en `CACHE_DIR` y sobrevive a reinicios.
4. Abre una vez cada vídeo en Chrome, acepta o rechaza el aviso de cookies de YouTube y, si sale un
   anuncio, déjalo terminar: durante los anuncios la extensión no locuta (a propósito).

Vídeos de la demo (voz original en catalán, La família del Super3):

| Vídeo | Id | Duración | Segmentos (modelos reales) |
| --- | --- | --- | --- |
| «El quiz dels animals» | `oAM37DuXX-U` | 70 s | 2 |
| «Hem de parlar» | `5XMczt1MS9Q` | 180 s | 4 (casi todo diálogo; caché calentada en 15 min) |

## Guion

| Tiempo | Qué se hace | Qué se oye o se ve |
| --- | --- | --- |
| 0:00–0:30 | Problema: casi ningún vídeo en catalán tiene audiodescripción. Abrir `youtube.com/watch?v=oAM37DuXX-U` con la extensión. | El lector (o la región viva) anuncia «Analitzant el vídeo» y luego «Totes les descripcions estan a punt». |
| 0:30–1:00 | Reproducir desde el principio. | A los 0 s suena la descripción en catalán (Matxa) y el vídeo baja al 25 %; después se restaura. |
| 1:00–1:30 | **Alt+Mayús+S** (estado) y **Alt+Mayús+R** (repetir). | Anuncia modo y segundos preparados; repite la última descripción. |
| 1:30–2:00 | **Alt+Mayús+P** (modo extendido) y volver al inicio. | El vídeo se pausa mientras suena la descripción y se reanuda solo. |
| 2:00–2:30 | Saltar hacia delante y hacia atrás, pausar. | Al saltar o pausar la locución se corta al momento; al volver atrás, las descripciones vuelven a sonar. |
| 2:30–3:00 | Cambiar a `5XMczt1MS9Q` (cambio de vídeo). Cerrar con la arquitectura: trozos de 30 s por delante de la posición, caché por vídeo, modelos de AINA. | Se cierra la sesión anterior (`bye`) y se abre otra (`hello`) sin audios solapados. |

Plan B sin red: página de prueba con un vídeo local (`python extension/mock/mock_server.py --page`
y abrir <http://localhost:8766/watch?local=merli>) contra el mismo backend, o el simulador del bloque A.

## Medidas reales (12 de diciembre de 2026)

**Prueba automática (backend real en `offline`, vídeo local de 180 s, `extension/tests/integration.spec.js`).**
`hello` `{source: "local", id, position: 0}` recibido por el backend. Saltar a 150 s mientras se
procesa el trozo 0 cambia el orden del planificador a 0, 5, 1, 2, 3, 4 (visión simulada de 1,5 s por
hueco y un solo trabajador). Un segmento del trozo 5 suena antes de 1 s desde su `start` con el vídeo
atenuado del 80 % al 20 % (25 % del volumen del usuario), que se restaura al terminar. La prueba tarda unos 16 s.

**YouTube con modelos reales (`oAM37DuXX-U`, 70 s, Chromium de Playwright con la extensión).**

- Calentado: conexión → `ready` 8,0 s (descarga con yt-dlp), `ready` → primer segmento 10,4 s; 2 segmentos, `complete` recibido.
- Con caché, en `youtube.com`: la extensión recibe todo al momento. La descripción en 0 s suena con el vídeo
  al 25 % y termina a los 2,5 s; durante el anuncio previo de YouTube no suena nada (`ad-showing`).
- Salto durante la locución: el audio se corta a los 13 ms y el volumen vuelve al 100 %. Pausa durante la locución: corte a los 23 ms.
- Al volver a 0 s, la descripción vuelve a sonar (cambio del bloque C, aprobado por Joan).
- **Alt+Mayús+S** anuncia «Audiodescripció activada. Atenuació. 69 segons preparats per endavant.»; **Alt+Mayús+R** repite la descripción.
- Modo extendido (**Alt+Mayús+P**): el vídeo queda pausado durante la descripción y se reanuda solo al terminar.
- Cambio de vídeo sin recargar (clic en un vídeo relacionado de YouTube): la extensión cierra la sesión, abre otra
  con el id nuevo y no queda audio sonando. Ese vídeo duraba 1.180 s y el backend respondió «El vídeo és massa llarg»
  (`video_too_long`), que la extensión anunció en catalán.
- La prueba con YouTube es frágil por los anuncios y la reproducción automática: hazla a mano antes de la demo.

Latencias por trozo con modelos reales: ver `docs/streaming.md` (visión 5–200 s por hueco).

## Limitaciones

- Sin caché la primera descripción tarda de segundos a minutos (Gemini). Calienta antes. Con la opción de espera (activada por defecto), el vídeo se pausa solo mientras no hay descripciones preparadas y continúa al llegar.
- Solo vídeos de hasta 10 minutos (`YT_MAX_SECONDS=600`). `YT_ALLOWLIST='*'` es solo para la demo local.
- Whisper está desactivado en streaming (`STREAM_TRANSCRIBE=1` lo activa, a costa de 20–100 s más).
- Vídeos con mucho diálogo tienen pocos huecos de ≥ 2 s y, por tanto, pocas descripciones.
- Un segmento que llega con la posición ya pasada de `start + 1 s` no suena en ese momento; sí suena si se vuelve atrás.
- La extensión solo tiene permiso de host para `localhost:8000`. `npm test` necesita libres los puertos 8000 y 8766,
  así que hay que parar el backend antes de lanzarlo.
- Si llegas a un vídeo desde la portada de YouTube en una pestaña nueva, recarga la página para inyectar la extensión.
