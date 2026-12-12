"""Tests del cliente Gemini (v4): config de velocidad, fallback 400 y petición de refuerzo."""

from __future__ import annotations

import dataclasses
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.app import config
from backend.app.clients import gemini


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    return buf.getvalue()


class _BadRequest(Exception):
    code = 400


class FakeClient:
    def __init__(self, behaviors):
        """`behaviors`: lista de funciones (config) -> texto, una por llamada."""
        self.behaviors = list(behaviors)
        self.configs = []
        self._lock = threading.Lock()
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, *, model, contents, config):
        with self._lock:
            self.configs.append(config)
            behavior = self.behaviors.pop(0)
        return SimpleNamespace(text=behavior(config))


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(gemini, "_extras_disabled", False)


def _setup(monkeypatch, client, **overrides):
    values = {"gemini_thinking_level": "low", "gemini_media_resolution": "medium",
              "gemini_hedge_seconds": 0.0}
    values.update(overrides)
    monkeypatch.setattr(gemini, "settings", dataclasses.replace(gemini.settings, **values))
    monkeypatch.setattr(gemini, "get_client", lambda: client)


def test_defaults_v3_sin_extras():
    """Los tests corren con ENGINE_V4=0: los ajustes por defecto no añaden nada (como engine-v3)."""
    assert not config.ENGINE_V4
    s = gemini.settings
    assert (s.gemini_thinking_level, s.gemini_media_resolution, s.gemini_hedge_seconds) == ("", "", 0.0)


def test_config_incluye_thinking_media_y_temperatura(monkeypatch):
    client = FakeClient([lambda c: "ok"])
    _setup(monkeypatch, client)
    assert gemini.describe_images([_png()], "hola") == "ok"
    cfg = client.configs[0]
    assert cfg.thinking_config.thinking_level.value == "LOW"
    assert cfg.media_resolution.value == "MEDIA_RESOLUTION_MEDIUM"
    assert cfg.temperature == 0.0


def test_config_vacia_solo_temperatura(monkeypatch):
    client = FakeClient([lambda c: "ok"])
    _setup(monkeypatch, client, gemini_thinking_level="", gemini_media_resolution="")
    gemini.describe_images([_png()], "hola")
    cfg = client.configs[0]
    assert cfg.temperature == 0.0 and cfg.thinking_config is None and cfg.media_resolution is None


def test_schema_se_mantiene_junto_a_los_extras(monkeypatch):
    client = FakeClient([lambda c: "{}"])
    _setup(monkeypatch, client)
    gemini.describe_images([_png()], "hola", response_schema={"type": "object"})
    cfg = client.configs[0]
    assert cfg.response_mime_type == "application/json"
    assert cfg.thinking_config is not None


def test_video_usa_los_extras(monkeypatch):
    client = FakeClient([lambda c: "ok"])
    _setup(monkeypatch, client)
    assert gemini.describe_video(b"clip", "hola") == "ok"
    assert client.configs[0].thinking_config is not None


def test_fallback_400_reintenta_sin_extras_y_recuerda(monkeypatch):
    def reject(cfg):
        raise _BadRequest("invalid argument")

    client = FakeClient([reject, lambda c: "ok", lambda c: "ok2"])
    _setup(monkeypatch, client)
    assert gemini.describe_images([_png()], "hola") == "ok"
    assert client.configs[0].thinking_config is not None
    assert client.configs[1].thinking_config is None and client.configs[1].temperature == 0.0
    assert gemini._extras_disabled is True
    assert gemini.describe_images([_png()], "hola") == "ok2"
    assert client.configs[2].thinking_config is None


def test_400_sin_extras_se_propaga(monkeypatch):
    def reject(cfg):
        raise _BadRequest("invalid argument")

    client = FakeClient([reject])
    _setup(monkeypatch, client, gemini_thinking_level="", gemini_media_resolution="")
    with pytest.raises(_BadRequest):
        gemini.describe_images([_png()], "hola")


def test_error_no_400_se_propaga(monkeypatch):
    def boom(cfg):
        raise RuntimeError("500")

    client = FakeClient([boom])
    _setup(monkeypatch, client)
    with pytest.raises(RuntimeError):
        gemini.describe_images([_png()], "hola")
    assert gemini._extras_disabled is False


def test_hedge_gana_cuando_la_primera_es_lenta(monkeypatch):
    def slow(cfg):
        time.sleep(0.5)
        return "lenta"

    client = FakeClient([slow, lambda c: "rapida"])
    _setup(monkeypatch, client, gemini_hedge_seconds=0.05)
    start = time.monotonic()
    assert gemini.describe_images([_png()], "hola") == "rapida"
    assert time.monotonic() - start < 0.4
    assert len(client.configs) == 2


def test_hedge_espera_a_la_otra_si_una_falla(monkeypatch):
    def slow_fail(cfg):
        time.sleep(0.15)
        raise RuntimeError("fallo")

    def slower_ok(cfg):
        time.sleep(0.2)
        return "ok"

    client = FakeClient([slow_fail, slower_ok])
    _setup(monkeypatch, client, gemini_hedge_seconds=0.05)
    assert gemini.describe_images([_png()], "hola") == "ok"


def test_sin_hedge_si_responde_rapido(monkeypatch):
    client = FakeClient([lambda c: "ok", lambda c: "no debe llamarse"])
    _setup(monkeypatch, client, gemini_hedge_seconds=0.5)
    assert gemini.describe_images([_png()], "hola") == "ok"
    assert len(client.configs) == 1


def test_video_sin_hedge_si_se_pide(monkeypatch):
    """La pasada de historia pasa hedge_seconds=0: nunca se duplica aunque tarde."""
    def slow(cfg):
        time.sleep(0.2)
        return "lenta"

    client = FakeClient([slow, lambda c: "no debe llamarse"])
    _setup(monkeypatch, client, gemini_hedge_seconds=0.05)
    assert gemini.describe_video(b"clip", "hola", hedge_seconds=0) == "lenta"
    assert len(client.configs) == 1
