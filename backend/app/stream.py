"""B4. WebSocket `/ws/stream`: audiodescripción en streaming (contrato: docs/fase-2-contrato.md).

Flujo: `hello` -> `status` fetching -> `ready` -> preparación del vídeo (con `status`
processing cada 5 s) -> segmentos ya en caché (los más cercanos a la posición primero)
-> alta en el planificador y reenvío de sus eventos. Una tarea receptora lee los
mensajes del cliente (así no se pierde ninguna posición) y el bucle principal es el
único que escribe en el socket.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from . import chunks, profile, sources, studio
from . import config
from .config import settings
from .pipeline.orchestrator import Steps, default_steps, offline_steps
from .scheduler import get_scheduler

log = logging.getLogger("descriu.stream")
router = APIRouter()

PROTOCOL = 1
HELLO_TIMEOUT = 30.0
PROCESSING_STATUS_EVERY = 5.0
PERIODIC_STATUS_EVERY = 3.0
_REASONS = ("tick", "seek", "play", "pause", "rate")


def _steps() -> Steps:
    """Pasos del pipeline: simulados si `STREAM_OFFLINE`, reales si no."""
    steps = offline_steps() if settings.stream_offline else default_steps()
    if not settings.stream_transcribe:
        steps = dataclasses.replace(steps, transcribe=None)  # ver STREAM_TRANSCRIBE
    return steps


def _cache_dir():
    return settings.cache_dir


class _Ended(Exception):
    """La conexión debe terminar; `reason` es "disconnect", "bye" o ("bad", mensaje)."""

    def __init__(self, reason: Any):
        self.reason = reason


class _BadMessage(Exception):
    pass


@dataclass
class _State:
    position: float = 0.0
    cid: str = field(default_factory=lambda: uuid.uuid4().hex)
    scheduler: Any = None
    seek: asyncio.Event = field(default_factory=asyncio.Event)
    recv: asyncio.Task | None = None


def _error(code: str, message: str, retryable: bool) -> dict[str, Any]:
    return {"type": "error", "code": code, "message": message, "retryable": retryable, "range": None}


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _parse(raw: str) -> dict[str, Any]:
    try:
        msg = json.loads(raw)
    except ValueError as e:
        raise _BadMessage("El missatge no és un JSON vàlid") from e
    if not isinstance(msg, dict):
        raise _BadMessage("El missatge ha de ser un objecte JSON")
    if not isinstance(msg.get("type"), str):
        raise _BadMessage("Falta el camp «type»")
    return msg


def _check_hello(msg: dict[str, Any]) -> tuple[str, str, float]:
    """Valida un `hello` y devuelve (source, id, position)."""
    video = msg.get("video")
    if not isinstance(video, dict) or video.get("source") not in ("youtube", "local") \
            or not isinstance(video.get("id"), str):
        raise _BadMessage("El camp «video» no és vàlid")
    position = msg.get("position", 0.0)
    if not _num(position) or not _num(msg.get("rate", 1.0)):
        raise _BadMessage("«position» i «rate» han de ser nombres")
    if not isinstance(msg.get("playing", False), bool):
        raise _BadMessage("«playing» ha de ser booleà")
    return video["source"], video["id"], max(0.0, float(position))


def _check_position(msg: dict[str, Any]) -> tuple[float, str]:
    if not (_num(msg.get("t")) and _num(msg.get("rate")) and isinstance(msg.get("playing"), bool)
            and msg.get("reason") in _REASONS):
        raise _BadMessage("El missatge «position» no és vàlid")
    return max(0.0, float(msg["t"])), msg["reason"]


def _status(state: str, position: float, message: str, ranges: list | None = None,
            ahead: float = 0.0) -> dict[str, Any]:
    return {"type": "status", "state": state, "position": position, "buffer_ahead": ahead,
            "ready_ranges": ranges or [], "message": message}


def _cfg_num(x: float) -> int | float:
    return int(x) if float(x).is_integer() else x


async def _receive(ws: WebSocket, st: _State) -> Any:
    """Lee los mensajes del cliente tras el `hello`; termina con el motivo del cierre."""
    while True:
        event = await ws.receive()
        if event["type"] == "websocket.disconnect":
            return "disconnect"
        raw = event.get("text")
        if raw is None:
            return ("bad", "Només s'accepten missatges de text")
        try:
            msg = _parse(raw)
            kind = msg["type"]
            if kind == "bye":
                return "bye"
            if kind != "position":
                raise _BadMessage("Tipus de missatge desconegut o fora de lloc")
            t, reason = _check_position(msg)
        except _BadMessage as e:
            return ("bad", str(e))
        st.position = t
        if st.scheduler is not None:
            st.scheduler.update(st.cid, t, reason)
        if reason == "seek":
            st.seek.set()


async def _with_status(send, st: _State, awaitable, state: str, message: str) -> Any:
    """Espera `awaitable` enviando `status` cada PROCESSING_STATUS_EVERY s (la descarga
    de YouTube puede tardar minutos y el contrato pide status al menos cada 5 s)."""
    work = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=PROCESSING_STATUS_EVERY)
            if done:
                return work.result()
            await send(_status(state, st.position, message))
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)


async def _race(st: _State, awaitable) -> Any:
    """Espera `awaitable`, pero se interrumpe si el cliente se va o envía algo inválido."""
    work = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({work, st.recv}, return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return work.result()
        raise _Ended(st.recv.result())
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)


async def _read_hello(ws: WebSocket) -> tuple[str, str, float]:
    try:
        event = await asyncio.wait_for(ws.receive(), HELLO_TIMEOUT)
    except asyncio.TimeoutError:
        raise _Ended(("bad", "No s'ha rebut el missatge «hello»")) from None
    if event["type"] == "websocket.disconnect":
        raise _Ended("disconnect")
    raw = event.get("text")
    if raw is None:
        raise _Ended(("bad", "Només s'accepten missatges de text"))
    try:
        msg = _parse(raw)
        if msg["type"] != "hello":
            raise _BadMessage("El primer missatge ha de ser «hello»")
        if msg.get("protocol") != PROTOCOL:
            raise _Ended(("proto", "Versió de protocol no compatible"))
        return _check_hello(msg)
    except _BadMessage as e:
        raise _Ended(("bad", str(e))) from None


def _order(segments: list, position: float) -> list:
    """Primero los que empiezan en la posición o después (ascendente), luego los anteriores."""
    ahead = sorted((s for s in segments if s.start >= position), key=lambda s: s.start)
    behind = sorted((s for s in segments if s.start < position), key=lambda s: -s.start)
    return ahead + behind


async def _session(ws: WebSocket, st: _State) -> None:
    send = ws.send_json
    source, vid, st.position = await _read_hello(ws)
    st.recv = asyncio.ensure_future(_receive(ws, st))

    await send(_status("fetching", st.position, "Obtenint el vídeo"))
    try:
        info = await _race(st, _with_status(send, st, sources.resolve(source, vid), "fetching",
                                            "Obtenint el vídeo"))
    except sources.SourceError as e:
        await send(_error(e.code, e.message, e.retryable))
        return
    except ValueError:
        await send(_error("bad_message", "Font de vídeo desconeguda", False))
        return
    await send({"type": "ready", "protocol": PROTOCOL, "video_id": info.video_id,
                "duration": info.duration, "title": info.title,
                "chunk_seconds": _cfg_num(settings.chunk_seconds),
                "buffer_target": _cfg_num(settings.buffer_target)})

    steps, cache_dir = _steps(), _cache_dir()
    # Un vídeo del estudio lleva su perfil (Breu/Extensa); los de demo, None (los ajustes de siempre).
    profile_name = studio.project_profile(info.video_id)
    prep_task = asyncio.ensure_future(
        chunks.prepare(info.video_id, info.path, steps=steps, cache_dir=cache_dir,
                       min_gap=profile.min_gap_for(profile_name)))
    # Si el cliente se va, la preparación sigue y queda en caché; solo se recoge su error.
    prep_task.add_done_callback(lambda t: t.cancelled() or t.exception())
    await send(_status("processing", st.position, "Analitzant el vídeo"))
    while True:
        done, _ = await asyncio.wait({prep_task, st.recv}, timeout=PROCESSING_STATUS_EVERY,
                                     return_when=asyncio.FIRST_COMPLETED)
        if st.recv in done:
            raise _Ended(st.recv.result())
        if prep_task in done:
            prep = prep_task.result()
            break
        await send(_status("processing", st.position, "Analitzant el vídeo"))

    min_gap = profile.min_gap_for(profile_name)
    params = chunks.params(prep, steps, min_gap, profile_name)
    # Instantánea de la caché y alta sin esperar entre ambas: no se pierde ningún segmento.
    cached = _order(chunks.cached_segments(prep, params, cache_dir), st.position)
    sch = get_scheduler(prep, steps=steps, params=params, cache_dir=cache_dir)
    q = sch.register(st.cid, st.position)
    st.scheduler = sch
    st.seek.clear()

    sent: set[str] = set()
    for seg in cached:
        if seg.id not in sent:
            sent.add(seg.id)
            await send({"type": "segment", "segment": seg.model_dump()})

    last_key: tuple | None = None
    last_at = 0.0

    async def send_status() -> None:
        nonlocal last_key, last_at
        msg = sch.status(st.position)
        last_key = (msg["state"], json.dumps(msg["ready_ranges"]))
        last_at = time.monotonic()
        await send(msg)

    await send_status()
    get = asyncio.ensure_future(q.get())
    seek = asyncio.ensure_future(st.seek.wait())
    try:
        while True:
            timeout = None if sch.is_complete else max(0.0, last_at + PERIODIC_STATUS_EVERY - time.monotonic())
            done, _ = await asyncio.wait({get, seek, st.recv}, timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            if st.recv in done:
                raise _Ended(st.recv.result())
            if seek in done:
                st.seek.clear()
                seek = asyncio.ensure_future(st.seek.wait())
                await send_status()
            if get in done:
                ev = get.result()
                get = asyncio.ensure_future(q.get())
                kind = ev.get("type")
                if kind == "segment":
                    if ev["segment"]["id"] not in sent:
                        sent.add(ev["segment"]["id"])
                        await send(ev)
                elif kind == "_changed":
                    msg = sch.status(st.position)
                    if (msg["state"], json.dumps(msg["ready_ranges"])) != last_key:
                        await send_status()
                elif kind in ("error", "complete"):
                    await send(ev)
            if not sch.is_complete and time.monotonic() - last_at >= PERIODIC_STATUS_EVERY:
                await send_status()
    finally:
        for t in (get, seek):
            t.cancel()


@router.websocket("/ws/stream")
async def stream(ws: WebSocket) -> None:
    await ws.accept()
    st = _State()
    try:
        await _session(ws, st)
        await _close(ws)
    except _Ended as e:
        reason = e.reason
        if isinstance(reason, tuple):
            code = "unsupported_protocol" if reason[0] == "proto" else "bad_message"
            await _try_send(ws, _error(code, reason[1], False))
        if reason != "disconnect":
            await _close(ws)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("error inesperado en /ws/stream")
        await _try_send(ws, _error("internal", "Error intern del servidor", True))
        await _close(ws)
    finally:
        if st.recv is not None and not st.recv.done():
            st.recv.cancel()
        if st.scheduler is not None:
            st.scheduler.unregister(st.cid)


async def _try_send(ws: WebSocket, msg: dict[str, Any]) -> None:
    try:
        if ws.application_state == WebSocketState.CONNECTED:
            await ws.send_json(msg)
    except Exception:  # noqa: BLE001
        pass


async def _close(ws: WebSocket) -> None:
    try:
        if ws.application_state == WebSocketState.CONNECTED:
            await ws.close(code=1000)
    except Exception:  # noqa: BLE001
        pass
