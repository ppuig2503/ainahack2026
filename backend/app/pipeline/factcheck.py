"""Verificación de la frase escrita contra la descripción visual (CatDecide sí/no)."""

from __future__ import annotations

import json

from backend.app.clients import aina
from backend.app.config import FACTCHECK_MIN_CONFIDENCE
from backend.app.pipeline.vision import VisionResult

FACT_QUESTION = {
    "fidel": {
        "type": "noul",
        "instructions": "Segons l'estat, la frase només diu coses que apareixen a la descripció "
                        "(o als personatges coneguts)?",
    }
}


def is_grounded(vision: VisionResult, sentence: str, known: list[str] | None = None) -> bool:
    """False només si CatDecide diu «no» amb confiança >= FACTCHECK_MIN_CONFIDENCE."""
    state = json.dumps({"descripcio": vision.description, "text_en_pantalla": vision.on_screen_text,
                        "personatges_coneguts": known or [], "frase": sentence}, ensure_ascii=False)
    answer = aina.decide(state, FACT_QUESTION)["fidel"]
    return not (answer["choice"] == "false" and answer["confidence"] >= FACTCHECK_MIN_CONFIDENCE)
