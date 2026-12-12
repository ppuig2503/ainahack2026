# Fichas de contexto manuales (plan B)

Si existe `data/context/<video_id>.json` (p. ej. `yt-AbCdEfGhIjK.json` o `merli.json`),
se usa tal cual como ficha del vídeo y NO se llama a Gemini para construirla.
Formato: ver `example.json` (ese fichero no se carga para ningún vídeo real).
Solo los personajes con `confidence` >= 0.6 entran en los prompts.
