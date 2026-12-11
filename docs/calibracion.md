# Calibración del umbral de hueco (T17)

Fecha: 2026-12-11

## Método

Cada vídeo se procesa con las APIs reales y con cada umbral (`min_gap`), sin tocar la caché de demo. Se mide: solape de la descripción con la voz del vídeo (VAD sobre el audio original; en modo pausa no cuenta porque el vídeo está parado), segmentos recortados (el audio dura más que el hueco en modo atenuado), frases de menos de 4 palabras (posible ininteligibilidad; hay que escucharlas) y cobertura (planos relevantes, con importancia >= 2 en algún umbral, que tienen descripción). Las columnas «forz.» suponen todos los segmentos en pausa, como el botón Modo estès del reproductor.

## merli

| Umbral (s) | Huecos | Segmentos | Cobertura % | Solape s / segs | Recortados | Frases cortas | Pausas/min | Añade s | Pausas/min forz. | Añade s forz. |
|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 1 | 1 | 33 | 0.00 / 0 | 0 | 0 | 0.0 | 0 | 1.06 | 1.54 |
| 1.5 | 1 | 1 | 33 | 0.00 / 0 | 0 | 0 | 0.0 | 0 | 1.06 | 1.8 |
| 1.2 | 3 | 3 | 100 | 0.50 / 1 | 1 | 1 | 0.0 | 0 | 3.18 | 5.45 |

Frases cortas: [1.2 s] «Aplaudeixen.»

## pa_negre

| Umbral (s) | Huecos | Segmentos | Cobertura % | Solape s / segs | Recortados | Frases cortas | Pausas/min | Añade s | Pausas/min forz. | Añade s forz. |
|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 4 | 3 | 75 | 0.85 / 1 | 1 | 0 | 1.06 | 5.23 | 3.17 | 13.06 |
| 1.5 | 5 | 4 | 100 | 1.25 / 2 | 2 | 0 | 1.06 | 5.19 | 4.22 | 16.32 |
| 1.2 | 6 | 4 | 100 | 0.84 / 1 | 1 | 0 | 0.0 | 0 | 4.22 | 14.46 |

## plats_bruts

| Umbral (s) | Huecos | Segmentos | Cobertura % | Solape s / segs | Recortados | Frases cortas | Pausas/min | Añade s | Pausas/min forz. | Añade s forz. |
|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 3 | 3 | 67 | 2.26 / 1 | 2 | 0 | 0.0 | 0 | 3.05 | 20.82 |
| 1.5 | 3 | 3 | 67 | 0.00 / 0 | 0 | 0 | 0.0 | 0 | 3.05 | 8.84 |
| 1.2 | 4 | 4 | 100 | 7.75 / 2 | 3 | 0 | 0.0 | 0 | 4.07 | 26.97 |

## Recomendación

**MIN_GAP_SECONDS = 2**. Ningún umbral cumple todos los criterios; se mantiene 2 s.

## Verificación manual

- [ ] Escuchar las frases marcadas como cortas y confirmar que se entienden.
- [ ] Reproducir merli en el reproductor web con Mode estès activado y confirmar que no hay cortes.
