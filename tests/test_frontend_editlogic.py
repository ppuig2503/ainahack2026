"""La lógica pura del editor del estudio (frontend/editlogic.js) se prueba con node."""

import shutil
import subprocess
from pathlib import Path

import pytest

TEST_JS = Path(__file__).resolve().parents[1] / "frontend" / "editlogic.test.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node no instalado")
def test_editlogic_js_tests_pass():
    res = subprocess.run(["node", "--test", str(TEST_JS)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
