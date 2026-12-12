import pytest

from backend.app import config


@pytest.fixture
def full_path(monkeypatch):
    """El camino largo de los momentos clave (KEY_PATH="full"); el predeterminado es "simple"."""
    monkeypatch.setattr(config, "KEY_PATH", "full")
