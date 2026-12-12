"""B4: WebSocket /ws/stream, todo sin red (pasos simulados y vídeo local `minut_felic_1`)."""

import dataclasses
import json
import queue
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import chunks, sources, stream
from backend.app.config import ROOT_DIR, settings as real_settings
from backend.app.main import app
from backend.app.pipeline import orchestrator
from backend.app.schemas import StreamSegment

YID = "abcdefghijk"


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = dataclasses.replace(real_settings, cache_dir=tmp_path, yt_allowlist=frozenset({YID}),
                            yt_max_seconds=900.0)
    monkeypatch.setattr(sources, "settings", s)
    monkeypatch.setattr(stream, "settings", s)
    monkeypatch.setattr(chunks, "settings", s)
    monkeypatch.setattr(stream, "_steps", orchestrator.offline_steps)
    monkeypatch.setattr(stream, "_cache_dir", lambda: tmp_path)
    calls = []
    real = chunks.process_gaps

    async def counting(*a, **k):
        calls.append(1)
        return await real(*a, **k)

    monkeypatch.setattr(chunks, "process_gaps", counting)
    return tmp_path, calls


def hello(vid="minut_felic_1", source="local", position=0.0, **over):
    msg = {"type": "hello", "protocol": 1, "video": {"source": source, "id": vid},
           "position": position, "playing": True, "rate": 1.0}
    return {**msg, **over}


class WS:
    """Envoltorio con receive temporizado para que ningún test se cuelgue."""

    def __init__(self, ws):
        self.ws, self.q, self.raw = ws, queue.Queue(), []
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while True:
            try:
                text = self.ws.receive_text()
            except Exception as e:  # cierre del servidor
                self.q.put(e)
                return
            self.q.put(text)

    def recv(self, timeout=30):
        item = self.q.get(timeout=timeout)
        if isinstance(item, Exception):
            self.q.put(item)
            raise item
        self.raw.append(item)
        return json.loads(item)

    def until(self, kind, timeout=30):
        out = []
        while True:
            m = self.recv(timeout)
            out.append(m)
            if m["type"] == kind:
                return out

    def send(self, msg):
        self.ws.send_text(msg if isinstance(msg, str) else json.dumps(msg))


def session(client, first):
    cm = client.websocket_connect("/ws/stream")
    ws = cm.__enter__()
    w = WS(ws)
    w.cm = cm
    w.send(first)
    return w


def finish(w):
    try:
        w.send({"type": "bye"})
    except Exception:
        pass
    w.cm.__exit__(None, None, None)


def test_sesion_completa(env):
    tmp, _ = env
    with TestClient(app) as client:
        w = session(client, hello())
        first = w.recv()
        assert first["type"] == "status" and first["state"] == "fetching"
        assert first["buffer_ahead"] == 0 and first["ready_ranges"] == []
        ready = w.recv()
        assert ready["type"] == "ready" and ready["video_id"] == "minut_felic_1" and ready["protocol"] == 1
        assert ready["chunk_seconds"] == 30 and ready["buffer_target"] == 60
        msgs = w.until("complete")
        w.raw_all = list(w.raw)
        assert any(m["type"] == "status" for m in msgs)
        segs = [m["segment"] for m in msgs if m["type"] == "segment"]
        assert segs
        ids = [s["id"] for s in segs]
        assert len(ids) == len(set(ids))
        for s in segs:
            StreamSegment.model_validate(s)
            assert (tmp / "minut_felic_1" / s["audio_url"].rsplit("/", 1)[1]).is_file()
        assert msgs[-1] == {"type": "complete", "segments": len(set(ids))}
        # secretos y rutas (test 4)
        for raw in w.raw:
            for bad in ("API_KEY", "sk-", "AIza", str(ROOT_DIR), str(tmp), "Traceback"):
                assert bad not in raw
            def strings(x):
                if isinstance(x, str):
                    yield x
                elif isinstance(x, dict):
                    for v in x.values():
                        yield from strings(v)
                elif isinstance(x, list):
                    for v in x:
                        yield from strings(v)
            for v in strings(json.loads(raw)):
                assert not v.startswith("/") or v.startswith("/media/")
        finish(w)


def test_segundo_cliente_y_reconexion(env):
    tmp, calls = env
    with TestClient(app) as client:
        w = session(client, hello())
        first_ids = [m["segment"]["id"] for m in w.until("complete") if m["type"] == "segment"]
        finish(w)
        n_calls = len(calls)
        assert n_calls > 0
        for pos in (0.0, 30.0):
            w = session(client, hello(position=pos))
            assert w.recv()["state"] == "fetching"
            w.recv()  # ready
            t0 = time.monotonic()
            msgs = w.until("complete", timeout=5)
            assert time.monotonic() - t0 < 1.5
            segs = [m["segment"] for m in msgs if m["type"] == "segment"]
            assert sorted(s["id"] for s in segs) == sorted(first_ids)
            starts = [s["start"] for s in segs]
            ahead = [x for x in starts if x >= pos]
            assert starts[:len(ahead)] == sorted(ahead)
            assert starts[len(ahead):] == sorted(starts[len(ahead):], reverse=True)
            finish(w)
        assert len(calls) == n_calls  # ningún trabajo nuevo


def bad_first(env, payload, code, retryable=False):
    with TestClient(app) as client:
        w = session(client, payload)
        msgs = []
        while True:
            m = w.recv(10)
            msgs.append(m)
            if m["type"] == "error":
                break
        assert msgs[-1] == {"type": "error", "code": code, "message": msgs[-1]["message"],
                            "retryable": retryable, "range": None}
        assert msgs[-1]["message"]
        with pytest.raises(WebSocketDisconnect):
            w.recv(10)
        w.cm.__exit__(None, None, None)


def test_errores_de_protocolo(env):
    bad_first(env, "{no es json", "bad_message")
    bad_first(env, "[1, 2]", "bad_message")
    bad_first(env, {"type": "position", "t": 1, "playing": True, "rate": 1, "reason": "tick"}, "bad_message")
    bad_first(env, {"type": "raro"}, "bad_message")
    bad_first(env, {"hola": 1}, "bad_message")
    bad_first(env, hello(protocol=2), "unsupported_protocol")
    bad_first(env, hello(position="x"), "bad_message")
    bad_first(env, {**hello(), "video": "minut_felic_1"}, "bad_message")
    bad_first(env, hello(source="ftp"), "bad_message")


def test_errores_de_video(env, monkeypatch):
    bad_first(env, hello("zzzzzzzzzzz", "youtube"), "video_not_allowed")
    monkeypatch.setattr(sources, "_yt_metadata", lambda i: {"duration": 99999, "title": "x"})
    bad_first(env, hello(YID, "youtube"), "video_too_long")
    bad_first(env, hello("no-existe"), "video_unavailable", retryable=True)


def test_mensajes_invalidos_tras_hello(env):
    with TestClient(app) as client:
        for bad in ("{roto", {"type": "hello", "protocol": 1, "video": {"source": "local", "id": "minut_felic_1"}},
                    {"type": "position", "t": 1, "playing": True, "rate": 1, "reason": "otra"}):
            w = session(client, hello())
            w.until("ready")
            w.send(bad)
            while True:
                m = w.recv(10)
                if m["type"] == "error":
                    break
            assert m["code"] == "bad_message" and m["retryable"] is False
            with pytest.raises(WebSocketDisconnect):
                while True:
                    w.recv(10)
            w.cm.__exit__(None, None, None)


def test_seek_envia_status(env):
    with TestClient(app) as client:
        w = session(client, hello())
        w.until("complete")
        w.send({"type": "position", "t": 40.0, "playing": True, "rate": 1.0, "reason": "seek"})
        while True:
            m = w.recv(5)
            if m["type"] == "status" and m["position"] == 40.0:
                break
        assert m["state"] in ("processing", "buffering", "ready", "complete")
        finish(w)


def test_descarga_lenta_envia_status_fetching_periodico(env, monkeypatch):
    """Mientras se descarga (puede tardar minutos) llega `status` fetching cada pocos segundos."""
    import time

    monkeypatch.setattr(stream, "PROCESSING_STATUS_EVERY", 0.2)
    monkeypatch.setattr(sources, "_yt_metadata", lambda i: {"duration": 60, "title": "x"})

    def slow_download(vid, dest):
        time.sleep(1.0)
        raise RuntimeError("connect timeout")

    monkeypatch.setattr(sources, "_yt_download", slow_download)
    with TestClient(app) as client:
        w = session(client, hello(YID, "youtube"))
        msgs = w.until("error", timeout=10)
        fetching = [m for m in msgs if m["type"] == "status" and m["state"] == "fetching"]
        assert len(fetching) >= 3
        assert msgs[-1]["code"] == "video_unavailable" and msgs[-1]["retryable"] is True
        finish(w)
