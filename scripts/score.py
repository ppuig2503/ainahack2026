"""Puntúa un manifest contra una respuesta de referencia (docs/gold/<vídeo>.json).

Por cada ítem de la referencia pregunta a ALIA si el texto de los segmentos lo cubre (SÍ/NO) y
muestra X/N con el veredicto de cada uno. Un ítem con `only_opening` solo mira el segmento de t=0.
Las referencias son SOLO para puntuar: el pipeline nunca las lee.

Uso:  python scripts/score.py <manifest.json> <gold.json>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OPENING_MAX_START = 1.0  # s; un segmento que empieza antes de esto es la apertura
MAX_TOKENS = 8


def load_segments(manifest: dict) -> list[dict]:
    return sorted(manifest.get("segments", []), key=lambda s: s["start"])


def select_segments(segments: list[dict], only_opening: bool) -> list[dict]:
    """Todos los segmentos o, con `only_opening`, solo el que empieza en t=0."""
    return [s for s in segments if s["start"] < OPENING_MAX_START] if only_opening else segments


def build_question(item: dict, segments: list[dict]) -> list[dict]:
    """Mensajes para ALIA: ¿el texto de los segmentos cubre el ítem? Responde SÍ o NO."""
    text = "\n".join(f"[{s['start']:.1f}s] {s['text']['ca']}" for s in segments) or "(sense text)"
    return [{"role": "system", "content": "Ets un avaluador estricte d'audiodescripcions. Respon només SÍ o NO."},
            {"role": "user", "content": (
                f"Audiodescripció (text locutat, amb l'instant de cada frase):\n{text}\n\n"
                f"Element a cobrir: {item['description']}\n\n"
                "El text cobreix aquest element de manera clara i fidel (no cal que sigui literal)? "
                "Si el text només en cobreix una part, o diu una cosa semblant però no els detalls "
                "demanats, respon NO. Respon només SÍ o NO.")}]


def parse_verdict(answer: str) -> bool:
    """SÍ/SI/YES al principio de la respuesta -> True; cualquier otra cosa -> False."""
    first = answer.strip().strip("«»\"'*.").lower().replace("í", "i")
    return first.startswith(("si", "yes", "true"))


def score(manifest: dict, gold: dict, ask) -> list[tuple[str, bool]]:
    """Veredicto por ítem; `ask(mensajes) -> texto` es el modelo (inyectable en los tests)."""
    segments = load_segments(manifest)
    return [(item["id"], parse_verdict(ask(build_question(item, select_segments(segments, item.get("only_opening", False)))))
             if select_segments(segments, item.get("only_opening", False)) else False)
            for item in gold["items"]]


def _alia(messages: list[dict]) -> str:
    from backend.app.clients import aina
    return aina.chat(messages, temperature=0.0, max_tokens=MAX_TOKENS)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", type=Path)
    p.add_argument("gold", type=Path)
    args = p.parse_args()
    verdicts = score(json.loads(args.manifest.read_text()), json.loads(args.gold.read_text()), _alia)
    for item_id, ok in verdicts:
        print(f"  {'OK ' if ok else 'NO '} {item_id}")
    print(f"score {sum(ok for _, ok in verdicts)}/{len(verdicts)}")


if __name__ == "__main__":
    main()
