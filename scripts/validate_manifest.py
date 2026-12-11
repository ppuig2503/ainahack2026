"""Valida un manifiesto contra el contrato (schemas.Manifest).

Uso: python scripts/validate_manifest.py [ruta]   (por defecto frontend/mock/manifest.json)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.schemas import Manifest  # noqa: E402

path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "frontend" / "mock" / "manifest.json"
manifest = Manifest.model_validate(json.loads(path.read_text(encoding="utf-8")))
print(f"OK: {path.name} valida ({manifest.video_id}, {len(manifest.segments)} segmentos)")
