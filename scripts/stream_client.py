#!/usr/bin/env python
"""Reproductor simulado para `/ws/stream` (B5): mide si los segmentos llegan a tiempo.

Avanza la posición `speed` segundos por segundo real desde `ready`, envía `position`
(reason "tick") cada segundo, y puede saltar (`--seek-at T:POS`) o cortar la conexión
(`--drop-at T`, con reconexión y espera exponencial 1, 2, 4, 8 ... máx. 30 s; el reloj
de reproducción sigue corriendo durante el corte). Los tiempos T son segundos de reloj
real desde el primer `ready`.

Clasificación de cada segmento único según la posición `p` de reproducción al llegar:
  - a tiempo:  p <= start.
  - saltado:   p > start y el segmento cae dentro del tramo [desde, hasta) de un salto
               hacia delante (seek) ya hecho: el usuario se lo saltó, no es retraso.
  - tarde:     p > start y p <= start + 30 (sin salto que lo explique).
  - obsoleto:  p > start + 30 (llega cuando ya quedó muy atrás; p. ej. los "anteriores"
               a la posición que el servidor envía al final de la caché).
Retraso = p - start (para los tarde). El porcentaje "a tiempo" es sobre los únicos.
Duplicados: mismo `id` recibido dos veces en la MISMA conexión (sería un fallo del
servidor). Reenviados: un `id` ya recibido en una conexión anterior que el servidor vuelve
a mandar desde la caché tras reconectar (esperado según el contrato). Ambos se descartan.

"Esperas de buffering": intervalos en que el último `status.buffer_ahead` fue < 10 s sin
estar completo.

Código de salida: 0 salvo error no reintentable recibido o no haber llegado nunca a `ready`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from typing import Any

import websockets

LATE_WINDOW = 30.0
BUFFER_LOW = 10.0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Reproductor simulado para /ws/stream")
    ap.add_argument("--url", default="ws://localhost:8000/ws/stream")
    ap.add_argument("--source", choices=["youtube", "local"], default="local")
    ap.add_argument("--id", required=True, help="videoId de YouTube o nombre del vídeo local")
    ap.add_argument("--start", type=float, default=0.0, help="posición inicial (s)")
    ap.add_argument("--speed", type=float, default=1.0, help="velocidad de reproducción")
    ap.add_argument("--seek-at", action="append", default=[], metavar="T:POS",
                    help="a los T s desde ready, saltar a POS (repetible)")
    ap.add_argument("--drop-at", action="append", default=[], type=float, metavar="T",
                    help="a los T s desde ready, cortar la conexión y reconectar (repetible)")
    ap.add_argument("--max-seconds", type=float, default=None, help="tope de tiempo real")
    ap.add_argument("--json", action="store_true", help="informe final en JSON")
    ap.add_argument("--quiet", action="store_true", help="no mostrar cada mensaje")
    args = ap.parse_args(argv)
    seeks = []
    for item in args.seek_at:
        try:
            t, pos = item.split(":")
            seeks.append((float(t), float(pos)))
        except ValueError:
            ap.error(f"--seek-at inválido: {item!r} (formato T:POS)")
    args.seeks = sorted(seeks)
    args.drops = sorted(args.drop_at)
    return args


class Player:
    def __init__(self, args: argparse.Namespace):
        self.a = args
        self.t0 = time.monotonic()
        # Reloj de reproducción: pos = base_pos + (ahora - base_t) * speed una vez `running`.
        self.running = False
        self.base_pos = args.start
        self.base_t = self.t0
        self.ready_at: float | None = None  # monotonic del primer ready
        self.duration: float | None = None
        self.complete: dict | None = None
        self.fatal: dict | None = None
        self.done = asyncio.Event()
        self.ws: Any = None
        self.session_ready = False
        # Métricas
        self.connect_to_ready: float | None = None
        self.first_segment_after_ready: float | None = None
        self.segs: dict[str, dict] = {}
        self.duplicates = 0
        self.resent = 0
        self.conn_ids: set[str] = set()
        self.errors: list[str] = []
        self.reconnections = 0
        self.seeks_done: list[tuple[float, float, float]] = []  # (t_wall, desde, hasta)
        self.trace: list[dict] = []  # tras cada seek, los 3 primeros starts recibidos
        self.buffer_low_since: float | None = None
        self.buffer_waits = 0
        self.buffer_wait_total = 0.0
        self.pending_seeks = list(args.seeks)
        self.pending_drops = list(args.drops)

    # --- reloj ---
    def pos(self) -> float:
        if not self.running:
            return self.base_pos
        return self.base_pos + (time.monotonic() - self.base_t) * self.a.speed

    def since_ready(self) -> float:
        return 0.0 if self.ready_at is None else time.monotonic() - self.ready_at

    def log(self, text: str) -> None:
        if not self.a.quiet:
            print(f"[{time.monotonic() - self.t0:7.2f}s p={self.pos():7.2f}] {text}", flush=True)

    # --- métricas ---
    def _buffer_update(self, ahead: float | None, complete: bool) -> None:
        now = time.monotonic()
        low = ahead is not None and ahead < BUFFER_LOW and not complete
        if low and self.buffer_low_since is None:
            self.buffer_low_since = now
            self.buffer_waits += 1
        elif not low and self.buffer_low_since is not None:
            self.buffer_wait_total += now - self.buffer_low_since
            self.buffer_low_since = None

    def on_segment(self, seg: dict) -> None:
        sid, start = seg["id"], float(seg["start"])
        if sid in self.conn_ids:
            self.duplicates += 1
            self.log(f"segment DUPLICADO {sid}")
            return
        self.conn_ids.add(sid)
        if sid in self.segs:
            self.resent += 1
            return
        p = self.pos()
        if self.first_segment_after_ready is None and self.ready_at is not None:
            self.first_segment_after_ready = time.monotonic() - self.ready_at
        if p <= start:
            kind = "a_tiempo"
        elif any(h > d and d <= start < h for _, d, h in self.seeks_done):
            kind = "saltado"
        elif p <= start + LATE_WINDOW:
            kind = "tarde"
        else:
            kind = "obsoleto"
        self.segs[sid] = {"start": start, "pos": p, "kind": kind, "late": max(0.0, p - start)}
        if self.trace and len(self.trace[-1]["starts"]) < 3:
            self.trace[-1]["starts"].append(start)
        self.log(f"segment {sid} start={start:.2f} [{kind}]")

    def on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "status":
            self._buffer_update(msg.get("buffer_ahead"), msg.get("state") == "complete")
            self.log(f"status {msg.get('state')} buffer_ahead={msg.get('buffer_ahead')}")
        elif kind == "segment":
            self.on_segment(msg["segment"])
        elif kind == "error":
            self.errors.append(msg.get("code", "?"))
            self.log(f"error {msg.get('code')} retryable={msg.get('retryable')}")
            if not msg.get("retryable", False):
                self.fatal = msg
                self.done.set()
        elif kind == "complete":
            self.complete = msg
            self._buffer_update(None, True)
            self.log(f"complete segments={msg.get('segments')}")
        elif kind != "ready":
            self.log(f"mensaje {kind}")

    # --- red ---
    async def send(self, msg: dict) -> None:
        if self.ws is not None:
            try:
                await self.ws.send(json.dumps(msg))
            except websockets.ConnectionClosed:
                pass

    async def recv_loop(self, ws: Any, t_connect: float) -> None:
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "ready":
                    self.session_ready = True
                    if self.ready_at is None:
                        self.connect_to_ready = time.monotonic() - t_connect
                        self.ready_at = time.monotonic()
                        self.duration = float(msg["duration"])
                        # El reloj arranca en el primer ready desde la posición inicial.
                        self.base_pos, self.base_t, self.running = self.a.start, self.ready_at, True
                    self.log(f"ready duration={msg['duration']}")
                else:
                    self.on_message(msg)
        except websockets.ConnectionClosed:
            pass

    async def do_seek(self, target: float) -> None:
        origin = self.pos()
        self.base_pos, self.base_t = target, time.monotonic()
        self.seeks_done.append((self.since_ready(), origin, target))
        self.trace.append({"seek_to": target, "starts": []})
        self.log(f"SEEK {origin:.1f} -> {target:.1f}")
        await self.send({"type": "position", "t": target, "playing": True,
                         "rate": self.a.speed, "reason": "seek"})

    async def control_loop(self, ws: Any) -> str:
        """Ticks, saltos y cortes mientras dura la conexión. Devuelve el motivo de salida."""
        next_tick = time.monotonic() + 1.0
        while not self.done.is_set():
            await asyncio.sleep(0.05)
            if ws.state.name != "OPEN":
                return "closed"
            if self.finished():
                self.done.set()
                return "finished"
            if self.ready_at is None:
                continue
            sr = self.since_ready()
            while self.pending_seeks and self.pending_seeks[0][0] <= sr:
                await self.do_seek(self.pending_seeks.pop(0)[1])
            if self.pending_drops and self.pending_drops[0] <= sr:
                self.pending_drops.pop(0)
                self.log("CORTE de conexión")
                ws.transport.abort()
                return "dropped"
            if time.monotonic() >= next_tick:
                next_tick += 1.0
                await self.send({"type": "position", "t": self.pos(), "playing": True,
                                 "rate": self.a.speed, "reason": "tick"})
        return "finished"

    def finished(self) -> bool:
        if self.a.max_seconds is not None and time.monotonic() - self.t0 >= self.a.max_seconds:
            return True
        if self.duration is None:
            return False
        p = self.pos()
        return (self.complete is not None and p >= self.duration) or p >= self.duration + 5

    async def run(self) -> None:
        backoff = 1.0
        while not self.done.is_set():
            t_connect = time.monotonic()
            try:
                ws = await websockets.connect(self.a.url, open_timeout=10)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
                self.log(f"no se pudo conectar: {e!r}; reintento en {backoff:.0f} s")
                if await self._wait(backoff):
                    break
                backoff = min(backoff * 2, 30.0)
                self.reconnections += 1
                continue
            self.ws = ws
            self.session_ready = False
            self.conn_ids = set()
            await self.send({"type": "hello", "protocol": 1,
                             "video": {"source": self.a.source, "id": self.a.id},
                             "position": self.pos(), "playing": True, "rate": self.a.speed})
            rx = asyncio.ensure_future(self.recv_loop(ws, t_connect))
            ctl = asyncio.ensure_future(self.control_loop(ws))
            await asyncio.wait({rx, ctl}, return_when=asyncio.FIRST_COMPLETED)
            reason = ctl.result() if ctl.done() and not ctl.cancelled() else "closed"
            for t in (rx, ctl):
                t.cancel()
            await asyncio.gather(rx, ctl, return_exceptions=True)
            if reason == "finished" or self.done.is_set():
                try:
                    await self.ws.send(json.dumps({"type": "bye"}))
                except Exception:  # noqa: BLE001
                    pass
                await ws.close()
                break
            if self.session_ready:
                backoff = 1.0  # la conexión llegó a ready: la espera vuelve a empezar
            self.reconnections += 1
            self.log(f"reconectando en {backoff:.0f} s")
            if await self._wait(backoff):
                break
            backoff = min(backoff * 2, 30.0)
        self._buffer_update(None, True)

    async def _wait(self, secs: float) -> bool:
        """Espera `secs` (con el reloj corriendo); True si hay que terminar."""
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if self.done.is_set() or self.finished():
                self.done.set()
                return True
            await asyncio.sleep(0.05)
        return False

    # --- informe ---
    def report(self) -> dict:
        kinds = {k: 0 for k in ("a_tiempo", "saltado", "tarde", "obsoleto")}
        for s in self.segs.values():
            kinds[s["kind"]] += 1
        late = [s["late"] for s in self.segs.values() if s["kind"] == "tarde"]
        n = len(self.segs)
        return {
            "conexion_a_ready_s": self.connect_to_ready,
            "ready_a_primer_segmento_s": self.first_segment_after_ready,
            "segmentos_unicos": n,
            "duplicados": self.duplicates,
            "reenviados_tras_reconectar": self.resent,
            "a_tiempo": kinds["a_tiempo"],
            "a_tiempo_pct": round(100 * kinds["a_tiempo"] / n, 1) if n else None,
            "tarde": kinds["tarde"],
            "saltados": kinds["saltado"],
            "obsoletos": kinds["obsoleto"],
            "retraso_max_s": round(max(late), 2) if late else None,
            "retraso_mediana_s": round(statistics.median(late), 2) if late else None,
            "esperas_buffering": self.buffer_waits,
            "esperas_buffering_total_s": round(self.buffer_wait_total, 2),
            "errores": self.errors,
            "reconexiones": self.reconnections,
            "complete": self.complete is not None,
            "complete_segmentos": self.complete.get("segments") if self.complete else None,
            "traza_tras_seek": self.trace,
            "posicion_final": round(self.pos(), 2),
            "duracion": self.duration,
            "tiempo_total_s": round(time.monotonic() - self.t0, 2),
        }

    def exit_code(self) -> int:
        return 1 if (self.fatal is not None or self.ready_at is None) else 0


def print_summary(r: dict) -> None:
    def f(x: Any, unit: str = "") -> str:
        return "-" if x is None else f"{x}{unit}"

    rows = [
        ("Conexión -> ready", f(r["conexion_a_ready_s"] and round(r["conexion_a_ready_s"], 2), " s")),
        ("Ready -> primer segmento", f(r["ready_a_primer_segmento_s"] and round(r["ready_a_primer_segmento_s"], 2), " s")),
        ("Segmentos únicos", r["segmentos_unicos"]),
        ("Duplicados (misma conexión)", r["duplicados"]),
        ("Reenviados tras reconectar", r["reenviados_tras_reconectar"]),
        ("A tiempo", f"{r['a_tiempo']} ({f(r['a_tiempo_pct'], ' %')})"),
        ("Tarde", r["tarde"]),
        ("Retraso máx / mediana", f"{f(r['retraso_max_s'], ' s')} / {f(r['retraso_mediana_s'], ' s')}"),
        ("Saltados por seek", r["saltados"]),
        ("Obsoletos (> 30 s atrás)", r["obsoletos"]),
        ("Esperas de buffering", f"{r['esperas_buffering']} ({r['esperas_buffering_total_s']} s)"),
        ("Errores", ", ".join(r["errores"]) or "ninguno"),
        ("Reconexiones", r["reconexiones"]),
        ("Complete", f"sí ({r['complete_segmentos']} segmentos)" if r["complete"] else "no"),
        ("Posición final / duración", f"{r['posicion_final']} / {f(r['duracion'])}"),
        ("Tiempo total", f"{r['tiempo_total_s']} s"),
    ]
    for t in r["traza_tras_seek"]:
        rows.append((f"Tras seek a {t['seek_to']}", "starts " + ", ".join(f"{s:.1f}" for s in t["starts"])))
    w = max(len(k) for k, _ in rows)
    print("\n=== Resumen ===")
    for k, v in rows:
        print(f"{k:<{w}}  {v}")


async def main_async(args: argparse.Namespace) -> int:
    player = Player(args)
    try:
        await player.run()
    except KeyboardInterrupt:
        pass
    r = player.report()
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print_summary(r)
    return player.exit_code()


def main() -> None:
    try:
        sys.exit(asyncio.run(main_async(parse_args())))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
