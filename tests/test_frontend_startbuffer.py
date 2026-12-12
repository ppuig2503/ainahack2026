"""La fórmula de arrencada progressiva del reproductor web (frontend/startbuffer.js) se prueba con node."""

import shutil
import subprocess
from pathlib import Path

import pytest

TEST_JS = Path(__file__).resolve().parents[1] / "frontend" / "startbuffer.test.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node no instalado")
def test_startbuffer_js_tests_pass():
    res = subprocess.run(["node", "--test", str(TEST_JS)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
