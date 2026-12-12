"""Arranca el backend real de Descriu para la prueba de integración (bloque C).

Uso: python extension/tests/real_backend.py <cache_dir> <log>
Modo offline (pasos simulados, sin red ni claves), un solo trabajador para que el orden
de los trozos sea observable, y caché vacía en <cache_dir>. Escribe en <log> una línea
JSON por `hello` recibido y por trozo que empieza el planificador. La visión simulada
tarda STUB_DELAY s por hueco (como un modelo lento) para que dé tiempo a saltar.
"""
import dataclasses
import json
import logging
import time
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
cache_dir, log_path = Path(sys.argv[1]), Path(sys.argv[2])
os.environ.update(STREAM_OFFLINE="1", STREAM_WORKERS="1", CACHE_DIR=str(cache_dir))
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import uvicorn  # noqa: E402

from backend.app import stream  # noqa: E402
from backend.app.main import app  # noqa: E402


def record(**row):
    with log_path.open("a", encoding="utf-8") as f:
        print(json.dumps(row), file=f)


_read_hello = stream._read_hello


async def read_hello(ws):
    source, vid, position = await _read_hello(ws)
    record(event="hello", source=source, id=vid, position=position)
    return source, vid, position

stream._read_hello = read_hello

STUB_DELAY = float(os.environ.get("DESCRIU_IT_STUB_DELAY", "1.5"))
_steps = stream._steps


def slow_steps():
    steps = _steps()
    vision = steps.vision

    def slow_vision(*args):
        time.sleep(STUB_DELAY)
        return vision(*args)
    return dataclasses.replace(steps, vision=slow_vision)

stream._steps = slow_steps


class Chunks(logging.Handler):
    def emit(self, r):
        if r.msg.startswith("inicio trozo"):
            record(event="chunk", n=r.args[0], focus=r.args[1])


logging.getLogger("descriu.scheduler").addHandler(Chunks())
logging.getLogger("descriu.scheduler").setLevel(logging.INFO)

uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
