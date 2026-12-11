# Medición de voz y prueba de Whisper (T6)

Medición realizada el 11 de diciembre de 2026 con el gateway AINA configurado
en el proyecto. Son resultados de una muestra pequeña, no una garantía de
calidad o velocidad para todas las voces, frases y condiciones de audio.

## Matxa

Modelo `matxa-tts-ca`, voz **2** (la predeterminada del proyecto), diez frases
de audiodescripción en catalán, las mismas para ambas velocidades. Se cuenta
como palabra cada unidad separada por espacios; las contracciones cuentan como
una palabra. La duración incluye todo el WAV recibido, también sus silencios.
El promedio es la suma de palabras dividida por la suma de duraciones, no la
media de las velocidades individuales.

| Speed | Frases | Palabras | Duración total | Palabras/s |
|---|---:|---:|---:|---:|
| 1,0 | 10 | 96 | 34,69 s | 2,767 |
| 1,2 | 10 | 96 | 28,92 s | 3,319 |

`WORDS_PER_SECOND = 2.77` en `backend/app/config.py` corresponde a speed 1,0
y a la voz 2; cambiar la voz o el modelo requiere repetir la medición. La
duración real de cada síntesis debe seguir comprobándose para ajustar el texto
al hueco. Repetir con `python scripts/voice_rate.py --voice 2`: el script guarda
las frases, duraciones, latencias de llamada y resultados individuales en
`CACHE_DIR/voice_rate.json` (o en la ruta indicada con `--output`).

## Whisper como contexto

Se extrajo el audio mono a 16 kHz de los clips del proyecto y se envió al
modelo `whisper-large-v3-ca` con el parámetro de idioma correspondiente.
No se calculó WER ni se dispone de transcripción humana completa para ambos
clips; las conclusiones son preliminares y solo aplican al uso como contexto.

| Idioma | Clip | ¿Útil como contexto? | Observación |
|---|---|---|---|
| Castellano | `pasion_oriental.mp4` (55 s) | **No, por ahora** | La salida mezcla castellano y catalán incluso con `language="es"`: aparecen formas como «No ho voy a coger», «ja està» y «no te agafes». Puede alterar el sentido; hace falta probar otro ASR o revisar manualmente. |
| Inglés | `tears_of_steel.mp4` (50 s) | **Sí, con reservas** | La conversación principal se recupera y coincide en gran parte con los [subtítulos ingleses del original](https://commons.wikimedia.org/wiki/TimedText:Tears_of_Steel_in_4k_-_Official_Blender_Foundation_release.webm.en.srt). Hay errores de detalle, por ejemplo «robotic club» por «robotic claws»; no usar como transcripción literal sin revisión. |

Para reproducir la prueba, extraer cada pista con ffmpeg (`-vn -ac 1 -ar
16000`) y llamar a `backend.app.clients.aina.transcribe` con la ruta WAV y
`language="es"` o `language="en"`, respectivamente. Los clips y sus licencias
están documentados en [data/videos/README.md](../data/videos/README.md).

## Pipeline completo (T16)

Medición del 2026-12-11 con las APIs reales. MAX_CONCURRENCY = 4.

### merli

| Paso | Suma (s) | Máx. por hueco (s) |
|---|---:|---:|
| ingest | 0.68 | - |
| gaps | 1.23 | - |
| transcribe | 3.67 | - |
| vision | 5.70 | 5.70 |
| decide | 0.88 | 0.88 |
| write | 1.54 | 1.54 |
| speak | 1.49 | 1.49 |

- Total (pared): 14.26 s ✅ (límite 90 s)
- Huecos: 1; segmentos: 1
- Caché: 0.002 s ✅ (límite 1 s)
- Resultado: ✅

### pa_negre

| Paso | Suma (s) | Máx. por hueco (s) |
|---|---:|---:|
| ingest | 0.51 | - |
| gaps | 0.27 | - |
| transcribe | 5.56 | - |
| vision | 82.57 | 39.54 |
| decide | 2.64 | 0.81 |
| write | 3.43 | 2.64 |
| speak | 5.20 | 3.44 |

- Total (pared): 51.77 s ✅ (límite 90 s)
- Huecos: 4; segmentos: 3
- Caché: 0.001 s ✅ (límite 1 s)
- Resultado: ✅

### plats_bruts

| Paso | Suma (s) | Máx. por hueco (s) |
|---|---:|---:|
| ingest | 0.50 | - |
| gaps | 0.22 | - |
| transcribe | 4.56 | - |
| vision | 30.46 | 15.67 |
| decide | 2.18 | 0.98 |
| write | 8.61 | 3.99 |
| speak | 10.34 | 4.71 |

- Total (pared): 30.70 s ✅ (límite 90 s)
- Huecos: 3; segmentos: 3
- Caché: 0.001 s ✅ (límite 1 s)
- Resultado: ✅

Nota: la suma de tiempos por paso supera el tiempo de pared porque los huecos se procesan en paralelo (hasta MAX_CONCURRENCY a la vez); `decide` se ejecuta en secuencia, hueco a hueco, porque depende de la descripción previa.
