"""B3. Planificador por vídeo: procesa los trozos por delante de la posición de los espectadores.

Un `Scheduler` por vídeo (y bucle de eventos) reparte los trozos entre `workers` tareas.
Cada tarea elige su siguiente trozo en el momento de empezar, así que un salto (seek)
reordena la cola al instante; los trozos en marcha nunca se cancelan.

Orden de la cola: primero los pendientes cuyo final queda después del foco (de menor a
mayor inicio, empezando por el trozo que contiene el foco) y luego los ya pasados, en
orden ascendente. Foco: posición del cliente que hizo el último `seek` o, si nadie ha
saltado, la posición más avanzada.

Eventos que reciben los clientes en su cola (dicts listos para enviar como JSON):
`segment`, `error` (chunk_failed), `_changed` (señal interna: recalcular el estado) y
`complete` (una sola vez, cuando todos los trozos han terminado).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from . import chunks
from .config import settings
from .pipeline.orchestrator import Steps

log = logging.getLogger("descriu.scheduler")

_MESSAGES = {
    "processing": "Preparant les descripcions",
    "buffering": "Carregant descripcions, un moment",
    "ready": "Descripcions a punt",
    "complete": "Totes les descripcions estan a punt",
}
_BUFFERING_BELOW = 10.0  # segundos de colchón por debajo de los cuales se muestra "buffering"
_EPS = 1e-6


class Scheduler:
    def __init__(self, prep: chunks.Prepared, *, steps: Steps, params: dict[str, Any],
                 cache_dir: Path | None = None, process_fn=chunks.process_chunk,
                 workers: int = settings.stream_workers) -> None:
        self.prep = prep
        self.steps = steps
        self.params = params
        self.cache_dir = cache_dir
        self.process_fn = process_fn
        self.workers = max(1, workers)
        self.trace: list[int] = []
        self._sem = asyncio.Semaphore(settings.max_concurrency)
        self._cond = asyncio.Condition()
        self._results: dict[int, chunks.ChunkResult] = {}  # trozos terminados bien
        self._failed: set[int] = set()
        self._running: set[int] = set()
        self._clients: dict[str, dict[str, Any]] = {}
        self._queues: dict[str, asyncio.Queue] = {}
        self._seek_client: str | None = None
        self._tasks: list[asyncio.Task] = []
        self._complete_sent = False
        self._key = (id(asyncio.get_running_loop()), prep.video_id)
        for n in range(prep.n_chunks):
            cached = chunks.load_chunk(prep, n, params, cache_dir)
            if cached is not None and cached.status == "done":
                self._results[n] = cached  # ya hecho: no entra en el trace

    # --- estado -----------------------------------------------------------------

    @property
    def done_chunks(self) -> set[int]:
        return set(self._results)

    @property
    def failed_chunks(self) -> set[int]:
        return set(self._failed)

    @property
    def running(self) -> set[int]:
        return set(self._running)

    @property
    def is_complete(self) -> bool:
        return len(self._results) + len(self._failed) >= self.prep.n_chunks

    @property
    def total_segments(self) -> int:
        return sum(len(r.segments) for r in self._results.values())

    def _focus(self) -> float:
        if self._seek_client in self._clients:
            return self._clients[self._seek_client]["position"]
        if self._clients:
            return max(c["position"] for c in self._clients.values())
        return 0.0

    def _queue_order(self) -> list[int]:
        """Pendientes en el orden en que deben procesarse según el foco actual."""
        focus = self._focus()
        pending = [n for n in range(self.prep.n_chunks)
                   if n not in self._results and n not in self._failed and n not in self._running]
        ahead = [n for n in pending if self.prep.chunk_range(n)[1] > focus]
        return ahead + [n for n in pending if n not in ahead]

    def status(self, position: float) -> dict[str, Any]:
        """Mensaje `status` del contrato para una posición de reproducción."""
        dur = self.prep.duration
        ranges: list[list[float]] = []
        for n in sorted(self._results):
            a, b = self.prep.chunk_range(n)
            if ranges and a <= ranges[-1][1] + _EPS:
                ranges[-1][1] = b
            else:
                ranges.append([a, b])
        ahead = 0.0
        reaches_end = False
        for a, b in ranges:
            if a <= position < b or (position == b == dur):
                ahead = b - position
                reaches_end = b >= dur - _EPS
        if self.is_complete:
            state = "complete"
        elif ahead >= settings.buffer_target or reaches_end:
            state = "ready"
        elif ahead < _BUFFERING_BELOW:
            state = "buffering"
        else:
            state = "processing"
        return {"type": "status", "state": state, "position": position,
                "buffer_ahead": round(ahead, 2), "ready_ranges": ranges, "message": _MESSAGES[state]}

    # --- clientes ---------------------------------------------------------------

    def _emit(self, event: dict[str, Any]) -> None:
        for q in self._queues.values():
            q.put_nowait(event)

    def _wake(self) -> None:
        async def notify() -> None:
            async with self._cond:
                self._cond.notify_all()
        asyncio.get_running_loop().create_task(notify())

    def register(self, client_id: str, position: float, playing: bool = True) -> asyncio.Queue:
        """Da de alta un cliente y devuelve la cola de sus eventos."""
        q: asyncio.Queue = asyncio.Queue()
        self._clients[client_id] = {"position": position, "playing": playing}
        self._queues[client_id] = q
        if self.is_complete:
            q.put_nowait(self._complete_event())
        self._ensure_workers()
        self._wake()
        return q

    def update(self, client_id: str, t: float, reason: str) -> None:
        """Actualiza la posición de un cliente (reason: tick|seek|play|pause|rate)."""
        c = self._clients.get(client_id)
        if c is None:
            return
        c["position"] = t
        if reason == "seek":
            self._seek_client = client_id
        elif reason == "play":
            c["playing"] = True
        elif reason == "pause":
            c["playing"] = False
        if reason == "seek":
            self._wake()

    def unregister(self, client_id: str) -> None:
        self._clients.pop(client_id, None)
        self._queues.pop(client_id, None)
        if self._seek_client == client_id:
            self._seek_client = None
        self._wake()
        self._maybe_close()

    def _complete_event(self) -> dict[str, Any]:
        return {"type": "complete", "segments": self.total_segments}

    # --- trabajo ----------------------------------------------------------------

    def _ensure_workers(self) -> None:
        self._tasks = [t for t in self._tasks if not t.done()]
        if self.is_complete:
            return
        while len(self._tasks) < self.workers:
            self._tasks.append(asyncio.get_running_loop().create_task(self._worker()))

    def _maybe_close(self) -> None:
        """Se quita del registro cuando no quedan clientes ni trozos en marcha."""
        if not self._clients and not self._running and _registry.get(self._key) is self:
            del _registry[self._key]

    async def _next(self) -> int | None:
        """Espera y devuelve el siguiente trozo a procesar; None si el worker debe terminar."""
        async with self._cond:
            while True:
                if not self._clients or self.is_complete:
                    return None
                order = self._queue_order()
                if order:
                    n = order[0]
                    self._running.add(n)
                    self.trace.append(n)
                    log.info("inicio trozo %d foco=%.1f cola=%s", n, self._focus(), order[:5])
                    return n
                await self._cond.wait()

    async def _worker(self) -> None:
        try:
            while (n := await self._next()) is not None:
                await self._run_chunk(n)
        finally:
            self._maybe_close()

    async def _run_chunk(self, n: int) -> None:
        t0 = time.perf_counter()
        start, end = self.prep.chunk_range(n)
        try:
            res = await self.process_fn(self.prep, n, steps=self.steps, params=self.params,
                                        cache_dir=self.cache_dir, sem=self._sem)
        except Exception as exc:  # process_chunk no lanza, pero una función inyectada podría
            res = chunks.ChunkResult(n, start, end, "failed", error=chunks._short_error(exc))
        self._running.discard(n)
        if res.status == "done":
            self._results[n] = res
            for seg in res.segments:
                self._emit({"type": "segment", "segment": seg.model_dump()})
        else:
            self._failed.add(n)
            self._emit({"type": "error", "code": "chunk_failed", "retryable": True,
                        "message": "No s'ha pogut descriure un tram del vídeo", "range": [start, end]})
        log.info("fin trozo %d estado=%s t=%.2fs timings=%s", n, res.status,
                 time.perf_counter() - t0, res.timings)
        self._emit({"type": "_changed"})
        if self.is_complete and not self._complete_sent:
            self._complete_sent = True
            self._emit(self._complete_event())
        async with self._cond:
            self._cond.notify_all()


_registry: dict[tuple[int, str], Scheduler] = {}


def get_scheduler(prep: chunks.Prepared, *, steps: Steps, params: dict[str, Any],
                  cache_dir: Path | None = None, process_fn=None) -> Scheduler:
    """Planificador vivo del vídeo en este bucle de eventos, o uno nuevo."""
    key = (id(asyncio.get_running_loop()), prep.video_id)
    sch = _registry.get(key)
    if sch is None:
        sch = Scheduler(prep, steps=steps, params=params, cache_dir=cache_dir,
                        process_fn=process_fn or chunks.process_chunk)
        _registry[key] = sch
    return sch
