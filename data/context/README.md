# Fichas de contexto manuales (plan B)

Si existe `data/context/<video_id>.json` (p. ej. `yt-AbCdEfGhIjK.json` o `merli.json`),
se usa tal cual como ficha del vídeo y NO se llama a Gemini para construirla.
Formato: ver `example.json` (ese fichero no se carga para ningún vídeo real).
Solo los personajes con `confidence` >= 0.6 entran en los prompts.

Camps opcionals de cada personatge: `gender` (`"m"`, `"f"` o `""` si no es sap) i `short_ca`
(nom curt habitual, p. ex. `Goku` per a `Son Goku`; buit = igual que `name_ca`). Amb `gender`,
el text en català corregeix els articles («en Goku», «la Bulma», «l'Arale», «d'en Vegeta») i usa
el nom complet la primera vegada i el curt després.
