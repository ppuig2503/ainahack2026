import os

# Los tests existentes prueban el motor v3: ENGINE_V4 apagado antes de importar la configuración (así los
# ajustes de Gemini toman los valores por defecto de v3). Los tests de v4 lo encienden con el fixture `v4`.
os.environ["ENGINE_V4"] = "0"

import pytest  # noqa: E402

from backend.app import config  # noqa: E402


@pytest.fixture(autouse=True)
def _engine_v3(monkeypatch):
    """Por defecto, ENGINE_V4=False (comportamiento exacto de engine-v3)."""
    monkeypatch.setattr(config, "ENGINE_V4", False)
    monkeypatch.setattr(config, "DECIDE_MODE", "both")  # los tests prueban la decisión combinada salvo que digan otra


@pytest.fixture
def v4(monkeypatch):
    """Enciende el motor v4 «avanzado» para un test."""
    monkeypatch.setattr(config, "ENGINE_V4", True)


@pytest.fixture
def full_path(monkeypatch):
    """El camino largo de los momentos clave (KEY_PATH="full"); el predeterminado es "simple"."""
    monkeypatch.setattr(config, "KEY_PATH", "full")
