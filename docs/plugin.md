# Descriu para Chrome

La extensión reproduce la audiodescripción en catalán durante un vídeo de YouTube. Para probarla por primera vez, el simulador incluye un clip sintético de 40 segundos y cinco tonos de dos segundos. Cada tono tiene asociada una descripción distinta que también se puede leer con un lector de pantalla.

## Primera reproducción con el simulador

1. Desde la raíz del repositorio, instala las dependencias del simulador en un entorno Python 3.13 con `python -m pip install -r extension/mock/requirements.txt`.
2. En una terminal, ejecuta `python extension/mock/mock_server.py`. En otra, ejecuta `python extension/mock/mock_server.py --page`. Mantén ambas abiertas. El servidor escucha en el puerto 8000 y la página en el 8766. [Comprobar el servidor](http://localhost:8000/health).
3. En Chrome 116 o posterior, abre `chrome://extensions`, activa **Modo de desarrollador**, pulsa **Cargar descomprimida** y selecciona la carpeta `extension` que contiene `manifest.json`.
4. Abre la [página de prueba](http://localhost:8766/watch?v=TESTVIDEO01) después de cargar la extensión. Pulsa Alt+Mayús+D (o el botón del popup) para activar la audiodescripción. Enfoca el vídeo y pulsa Espacio para reproducirlo. El primer tono empieza en el segundo 2 y los siguientes en los segundos 8, 14, 20 y 26. Con la salida «Lector de pantalla», escucharás el texto a través de tu lector.
5. Pulsa **Alt+Mayús+S** para consultar el modo y los segundos preparados. Usa el botón **Simula un anunci** de la página para ensayar una interrupción publicitaria.

Con el backend real en el puerto 8000, `http://localhost:8766/watch?local=<id>` reproduce `data/videos/<id>.mp4` y la extensión pide la audiodescripción de ese vídeo local (`source: "local"`). Al saltar hacia atrás, las descripciones que empiezan en la nueva posición o después vuelven a sonar.

Para probar en YouTube, abre un vídeo desde la portada o directamente con una URL `https://www.youtube.com/watch?v=…`. El cliente se conecta con el identificador de esa URL. Los cambios de vídeo dentro de esa pestaña abren una sesión nueva. Después de instalar o actualizar la extensión, recarga las pestañas de YouTube que ya estuvieran abiertas para que se inyecte el script.

## YouTube con audiodescripciones reales en Windows

El simulador del paso anterior **no genera audiodescripciones reales**. Detén el simulador que ocupa el puerto 8000 antes de arrancar el backend real. Desde PowerShell, en la raíz del proyecto:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
winget install --id Gyan.FFmpeg --exact --accept-package-agreements --accept-source-agreements
```

Cierra y abre PowerShell para que encuentre `ffmpeg` y `ffprobe`. Instala también Node.js 20 o posterior (o Deno) para que yt-dlp pueda resolver los desafíos JavaScript de YouTube. Copia `.env.example` a `.env` si todavía no existe y configura las claves AINA y Gemini. Después ejecuta:

```powershell
$env:YT_ALLOWLIST = '*'
$env:STREAM_OFFLINE = '0'
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Deja esa terminal abierta. En [el diagnóstico del servidor](http://localhost:8000/health), el backend real muestra `keys` y `models`; el simulador solo devuelve `status`. Recarga la extensión en `chrome://extensions`, recarga la pestaña de YouTube y activa el botón. El popup muestra el progreso o el error del servidor. La primera preparación puede tardar varios minutos y utiliza las API configuradas. El servidor admite vídeos accesibles para `yt-dlp` de hasta 600 segundos por defecto; no garantiza acceso a vídeos privados, restringidos o en directo. Ajusta `YT_MAX_SECONDS` y `YT_ALLOWLIST` según tus necesidades antes de arrancar. La opción `*` es para uso local: permite procesar cualquier ID que cumpla esos límites.

## Atajos

| Atajo | Acción |
| --- | --- |
| Alt+Mayús+D | Activar o desactivar la audiodescripción. |
| Alt+Mayús+P | Alternar la atenuación y el modo extendido. |
| Alt+Mayús+R | Repetir la última descripción. |
| Alt+Mayús+S | Anunciar el estado, el modo y los segundos preparados por delante. |

Los atajos funcionan en la página y están registrados en Chrome para la pestaña activa. Si otra extensión ya usa una combinación, revisa `chrome://extensions/shortcuts`. Los controles del vídeo conservan sus teclas habituales.

## Un solo botón y permisos

El popup de **Descriu** tiene un único botón, «Audiodescripció», con `aria-pressed` y el texto visible «Activada» o «Desactivada». Recibe el foco al abrirse, así que Intro o Espacio lo conmutan de inmediato. Debajo hay una línea de estado (región `aria-live="polite"`) y la drecera real leída con `chrome.commands.getAll`; se cambia en `chrome://extensions/shortcuts`. No hay más controles.

- **Estado por pestaña**, en `chrome.storage.session`. Empieza desactivada. Al activarla en una página con vídeo se abre el flujo `/ws/stream`; al desactivarla se corta la voz, se restaura el volumen y se cierra la conexión. Sin vídeo, indica que no se detecta y sigue desactivada.
- **Confirmación sin vista** (botón o Alt+Mayús+D, incluso con el popup cerrado): región viva oculta en la página («Audiodescripció activada/desactivada»), voz breve con **Matxa**, la misma de las descripciones: `extension/audio/{on,off,noVideo}.mp3`, generados con `scripts/make_extension_prompts.py` (mismo TTS, velocidad y normalización a -16 LUFS). Los reproduce el script de contenido a volumen fijo (no depende del vídeo) y una descripción a tiempo corta la confirmación con un fundido de ~50 ms; sin script de contenido, un documento offscreen (`src/offscreen.html`); como último recurso, `chrome.tts` (`ca-ES`), insignia «ON» y título «Descriu: activada/desactivada» en la barra.
- **Volumen**: la descripción suena al volumen del vídeo (`video.volume`, silenciosa si `muted`), también al usar el control de YouTube. La atenuación no lo modifica: se recuerda el nivel de la persona y se restaura al terminar.
- **Valores fijos**: atenuación al modo `duck` con el vídeo al 25 %, salida por voz, espera activada, sin texto en pantalla. Se pueden cambiar escribiendo en `chrome.storage.sync` (`mode`, `output`, `duckLevel`, `wait`, `showText`). Alt+Mayús+P alterna atenuación y modo extendido.
- **URL del servidor**: única opción, en la página de opciones (`chrome://extensions` → Detalles → Opciones). Admite un origen HTTP o HTTPS (`http://localhost:8000` por defecto). Para otra dirección, el servidor debe permitir GET por CORS desde `chrome-extension://<id>`.
- Permisos: `storage`, `offscreen`, `tts` (solo último recurso) y el host del backend local. El script de contenido se declara para YouTube y la página de prueba, y `audio/*.mp3` es accesible desde esas mismas páginas.
- La espera («Esperant les descripcions») pausa el vídeo si el servidor aún no ha preparado el tramo, y lo reanuda con 10 s listos por delante. No actúa durante anuncios ni sin conexión.

## Pruebas automáticas

Con Node 20 o posterior y los puertos 8000 y 8766 libres, ejecuta desde la raíz:

```sh
cd extension
npm test
```

El comando instala las dependencias del archivo de bloqueo, el Chromium de Playwright y un entorno Python aislado para el simulador. La primera ejecución necesita conexión a internet. En Linux mínimo, instala también las bibliotecas de sistema que indique Playwright (`npx playwright install-deps chromium`). Las pruebas abren un perfil temporal de Chromium con la extensión instalada y cierran los servidores al terminar.

La batería comprueba el protocolo, el inicio real de reproducción, los cambios de volumen, la interrupción por pausa y salto, la reconexión, los anuncios publicitarios, los atajos, el botón único y el volumen. axe-core examina el popup y la capa inyectada. Para probar con NVDA, JAWS o VoiceOver, activa la salida con `chrome.storage.sync.set({output:"reader"})` y escucha las cinco descripciones mientras reproduces el clip.

## Opciones del simulador

Puedes combinar `--delay 3` (segundos de espera antes de los segmentos), `--duplicate` (envío doble), `--drop-after 5` (segundos hasta cerrar cada conexión) y `--error video_not_allowed` (envío de un error del contrato). Con `--port 8080` puedes probar otra dirección local. El registro `extension/mock/messages.jsonl` contiene una línea por mensaje recibido con su hora y conexión. Se puede cambiar con `--log ruta`.

El simulador produce tonos. La voz generada para vídeos reales depende del servidor de streaming del bloque B. El navegador puede requerir un gesto de reproducción antes de permitir audio. Las comprobaciones automáticas leen los anuncios del DOM y no miden el tiempo que un lector de pantalla tarda en verbalizarlos. [Contrato del streaming](fase-2-contrato.md).
