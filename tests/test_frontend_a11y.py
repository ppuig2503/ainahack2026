"""Utilidades de accesibilidad del frontend (frontend/a11y.js) probadas con node, y la ruta /accessibilitat."""

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app

TEST_JS = Path(__file__).resolve().parents[1] / "frontend" / "a11y.test.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node no instalado")
def test_a11y_js_tests_pass():
    res = subprocess.run(["node", "--test", str(TEST_JS)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr


def test_accessibility_page_is_served():
    res = TestClient(app).get("/accessibilitat")
    assert res.status_code == 200
    assert 'lang="ca"' in res.text and "<h1" in res.text
