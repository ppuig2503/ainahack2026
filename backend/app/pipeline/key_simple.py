"""Camino simple de un momento clave: la pasada de historia ya da la frase en catalán (`text_ca`).

Solo limpieza mecánica (`write.mechanical`). Un único CatDecide la compara con la descripción inglesa;
si dice que no, o si no había `text_ca`, ALIA traduce literalmente la descripción inglesa. Nunca se
descarta un momento clave, ni hay reescrituras, etiquetas del reparto ni fact check en bucle.
"""

from __future__ import annotations

import logging
from typing import Any

from .events import Event
from .vision import VisionResult
from .write import mechanical

log = logging.getLogger("descriu.pipeline")


async def key_text(steps: Any, event: Event, budget: int, timing: dict[str, float], call: Any) -> str:
    """Frase hablada de un momento clave. `call` es `orchestrator._call` (hilo + reintentos)."""
    text = mechanical(event.text_ca) if event.text_ca.strip() else ""
    vis = VisionResult(description=event.description)
    if text:
        grounded = True
        if steps.factcheck is not None:
            try:
                grounded = await call("decide", steps.factcheck, vis, text, [], timing=timing)
            except Exception as exc:  # noqa: BLE001
                log.warning("key: el fact check ha fallat (%s); es manté la frase", exc)
        if grounded:
            return text
        log.info("key: la frase no és fidel (%s); es tradueix la descripció literalment", text)
    if steps.translate is None:
        return text or mechanical(event.description)
    try:
        return mechanical(await call("write", steps.translate, event.description, budget, timing=timing))
    except Exception as exc:  # noqa: BLE001
        log.warning("key: la traducció ha fallat (%s)", exc)
        return text
