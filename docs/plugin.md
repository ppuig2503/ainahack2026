# Descriu para Chrome

La extensión reproduce la audiodescripción en catalán durante un vídeo de YouTube. Para probarla por primera vez, el simulador incluye un clip sintético de 40 segundos y cinco tonos de dos segundos. Cada tono tiene asociada una descripción distinta que también se puede leer con un lector de pantalla.

## Primera reproducción con el simulador

1. Desde la raíz del repositorio, instala las dependencias del simulador en un entorno Python 3.13 con `python -m pip install -r extension/mock/requirements.txt`.
2. En una terminal, ejecuta `python extension/mock/mock_server.py`. En otra, ejecuta `python extension/mock/mock_server.py --page`. Mantén ambas abiertas. El servidor escucha en el puerto 8000 y la página en el 8766. [Comprobar el servidor](http://localhost:8000/health).
3. En Chrome 116 o posterior, abre `chrome://extensions`, activa **Modo de desarrollador**, pulsa **Cargar descomprimida** y selecciona la carpeta `extension` que contiene `manifest.json`.
4. Abre la [página de prueba](http://localhost:8766/watch?v=TESTVIDEO01) después de cargar la extensión. La audiodescripción está activada inicialmente. Enfoca el vídeo y pulsa Espacio para reproducirlo. El primer tono empieza en el segundo 2 y los siguientes en los segundos 8, 14, 20 y 26. Con la salida «Lector de pantalla», escucharás el texto a través de tu lector.
5. Pulsa **Alt+Mayús+S** para consultar el modo y los segundos preparados. Usa el botón **Simula un anunci** de la página para ensayar una interrupción publicitaria.

Con el backend real en el puerto 8000, `http://localhost:8766/watch?local=<id>` reproduce `data/videos/<id>.mp4` y la extensión pide la audiodescripción de ese vídeo local (`source: "local"`). Al saltar hacia atrás, las descripciones que empiezan en la nueva posición o después vuelven a sonar.

Para probar en YouTube, abre directamente una URL `https://www.youtube.com/watch?v=…`. El cliente se conecta con el identificador de esa URL. Los cambios de vídeo dentro de esa pestaña abren una sesión nueva. Si llegas desde la portada de YouTube en una pestaña recién abierta, recarga la página de reproducción para inyectar la extensión.

## Atajos

| Atajo | Acción |
| --- | --- |
| Alt+Mayús+D | Activar o desactivar la audiodescripción. |
| Alt+Mayús+P | Alternar la atenuación y el modo extendido. |
| Alt+Mayús+R | Repetir la última descripción. |
| Alt+Mayús+S | Anunciar el estado, el modo y los segundos preparados por delante. |

Los atajos funcionan en la página y están registrados en Chrome para la pestaña activa. Si otra extensión ya usa una combinación, revisa `chrome://extensions/shortcuts`. Los controles del vídeo conservan sus teclas habituales.

## Opciones y permisos

Abre **Descriu** desde el menú de extensiones. Usa Tab y Mayús+Tab para recorrer los controles, Espacio para marcar las casillas y las flechas para cambiar el modo, la salida o los niveles. Las preferencias se guardan al cambiar el control y se aplican en las pestañas abiertas.

- **Atura el vídeo fins que les descripcions estiguin a punt** (activada inicialmente): si la posición llega a un tramo que el servidor aún no ha preparado, la extensión pausa el vídeo, anuncia «Esperant les descripcions» y lo reanuda sola cuando hay 10 s listos por delante (o hasta el final). Si pulsas reproducir durante la espera, se respeta hasta el próximo salto. No actúa durante anuncios ni sin conexión con el servidor.
- **Atenuació** reduce el volumen original al porcentaje seleccionado (25 % inicialmente, ajustable entre 10 y 50 %). **Pausa (mode estès)** detiene el vídeo durante la locución y lo reanuda al terminar. Un segmento marcado como pausa por el servidor también usa este modo.
- **Veu** reproduce el audio del servidor. **Lector de pantalla** escribe la descripción en una región viva en catalán. **Veu i lector de pantalla** activa ambas salidas.
- **Volum de la descripció** ajusta el audio del servidor. **Mostra la descripció en pantalla** presenta el texto con alto contraste durante la descripción.
- **URL del servidor** admite un origen HTTP o HTTPS. La extensión abre `/ws/stream` (WS o WSS) y descarga los audios de `/media/` de ese mismo origen. Para una dirección distinta de `http://localhost:8000`, el servidor debe permitir peticiones GET mediante CORS desde `chrome-extension://<id>`. Encontrarás el identificador en `chrome://extensions`. El simulador incluye esta configuración.
- `storage` guarda las preferencias mediante la sincronización de Chrome. El permiso de host para el backend local permite al service worker descargar los audios. El script de contenido se declara para las páginas de reproducción de YouTube y la página de prueba local. Lee el vídeo, recibe el audio por un puerto de Chrome y lo reproduce desde una URL de objeto.

## Pruebas automáticas

Con Node 20 o posterior y los puertos 8000 y 8766 libres, ejecuta desde la raíz:

```sh
cd extension
npm test
```

El comando instala las dependencias del archivo de bloqueo, el Chromium de Playwright y un entorno Python aislado para el simulador. La primera ejecución necesita conexión a internet. En Linux mínimo, instala también las bibliotecas de sistema que indique Playwright (`npx playwright install-deps chromium`). Las pruebas abren un perfil temporal de Chromium con la extensión instalada y cierran los servidores al terminar.

La batería comprueba el protocolo, el inicio real de reproducción, los cambios de volumen, la interrupción por pausa y salto, la reconexión, los anuncios publicitarios, los atajos y el formulario. axe-core examina el popup y la capa inyectada. Para probar con NVDA, JAWS o VoiceOver, selecciona «Lector de pantalla» y escucha las cinco descripciones mientras reproduces el clip.

## Opciones del simulador

Puedes combinar `--delay 3` (segundos de espera antes de los segmentos), `--duplicate` (envío doble), `--drop-after 5` (segundos hasta cerrar cada conexión) y `--error video_not_allowed` (envío de un error del contrato). Con `--port 8080` puedes probar otra dirección local. El registro `extension/mock/messages.jsonl` contiene una línea por mensaje recibido con su hora y conexión. Se puede cambiar con `--log ruta`.

El simulador produce tonos. La voz generada para vídeos reales depende del servidor de streaming del bloque B. El navegador puede requerir un gesto de reproducción antes de permitir audio. Las comprobaciones automáticas leen los anuncios del DOM y no miden el tiempo que un lector de pantalla tarda en verbalizarlos. [Contrato del streaming](fase-2-contrato.md).
