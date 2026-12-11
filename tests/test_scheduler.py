"""B3: planificador por vídeo (sin red ni ffmpeg: `process_fn` simulada)."""

import asyncio
import time

from backend.app import chunks, scheduler
from backend.app.pipeline.ingest import IngestResult
from backend.app.schemas import StreamSegment, stream_segment_id


def make_prep(tmp_path, duration=300.0):
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", duration, [])
    return chunks.Prepared("vid", tmp_path / "fake.mp4", duration, ing, [], "", 30.0)


class Fake:
    """process_fn simulada: 0,05 s por trozo y un segmento en start+1."""

    def __init__(self, fail=(), delay=0.05, on_start=None):
        self.calls: list[int] = []
        self.fail = set(fail)
        self.delay = delay
        self.on_start = on_start

    async def __call__(self, prep, n, *, steps=None, params=None, cache_dir=None, sem=None, **kw):
        self.calls.append(n)
        if self.on_start:
            self.on_start(n)
        await asyncio.sleep(self.delay)
        start, end = prep.chunk_range(n)
        if n in self.fail:
            return chunks.ChunkResult(n, start, end, "failed", error="boom")
        sid = stream_segment_id(start + 1)
        seg = StreamSegment(id=sid, start=start + 1, end=start + 2, text={"ca": "x"},
                            audio_url=f"/media/vid/{sid}.wav", confidence=0.9)
        return chunks.ChunkResult(n, start, end, "done", [seg])


def mk(prep, tmp_path, fake, workers=1):
    return scheduler.Scheduler(prep, steps=None, params={}, cache_dir=tmp_path, process_fn=fake,
                               workers=workers)


async def drain(q, until="complete", timeout=5):
    out = []
    while True:
        ev = await asyncio.wait_for(q.get(), timeout)
        out.append(ev)
        if ev["type"] == until:
            return out


def test_orden_desde_cero(tmp_path):
    async def go():
        prep, fake = make_prep(tmp_path), Fake()
        s = mk(prep, tmp_path, fake)
        evs = await drain(s.register("a", 0.0))
        assert s.trace == list(range(10))
        assert sum(e["type"] == "segment" for e in evs) == 10
        assert evs[-1] == {"type": "complete", "segments": 10}
        assert sum(e["type"] == "complete" for e in evs) == 1
    asyncio.run(go())


def test_seek_reordena(tmp_path):
    async def go():
        prep = make_prep(tmp_path)
        t = {}
        s = None

        def on_start(n):
            if n == 0:
                t["seek"] = time.perf_counter()
                s.update("a", 150.0, "seek")
            elif n == 5:
                t["next"] = time.perf_counter()
        fake = Fake(on_start=on_start)
        s = mk(prep, tmp_path, fake)
        await drain(s.register("a", 0.0))
        assert s.trace == [0, 5, 6, 7, 8, 9, 1, 2, 3, 4]
        assert t["next"] - t["seek"] < 1.0
    asyncio.run(go())


def test_seek_despierta_worker_ocioso(tmp_path):
    async def go():
        prep, fake = make_prep(tmp_path), Fake(delay=0.01)
        s = mk(prep, tmp_path, fake, workers=2)
        q = s.register("a", 0.0)
        await drain(q)
        # con todo hecho no hay nada que despertar; aquí solo se comprueba que no se queda colgado
        s.update("a", 100.0, "seek")
        await asyncio.sleep(0.05)
        assert s.is_complete
    asyncio.run(go())


def test_dos_clientes_mismo_planificador(tmp_path):
    async def go():
        prep, fake = make_prep(tmp_path), Fake()
        kw = dict(steps=None, params={}, cache_dir=tmp_path, process_fn=fake)
        s1 = scheduler.get_scheduler(prep, **kw)
        s2 = scheduler.get_scheduler(prep, **kw)
        assert s1 is s2
        q1, q2 = s1.register("a", 0.0), s2.register("b", 100.0)
        await asyncio.gather(drain(q1), drain(q2))
        assert sorted(fake.calls) == list(range(10))
        s1.unregister("a")
        s1.unregister("b")
    asyncio.run(go())


def test_status(tmp_path):
    async def go():
        prep = make_prep(tmp_path)
        s = mk(prep, tmp_path, Fake())
        s._results = {n: chunks.ChunkResult(n, *prep.chunk_range(n), "done") for n in (0, 1, 3)}
        st = s.status(10.0)
        assert st["ready_ranges"] == [[0.0, 60.0], [90.0, 120.0]]
        assert (st["buffer_ahead"], st["state"], st["type"]) == (50.0, "processing", "status")
        assert s.status(95.0)["buffer_ahead"] == 25.0
        st = s.status(70.0)
        assert st["buffer_ahead"] == 0 and st["state"] == "buffering"
        s._results = {n: chunks.ChunkResult(n, *prep.chunk_range(n), "done") for n in (0, 1, 2)}
        assert s.status(0.0)["state"] == "ready"
        s._results = {n: chunks.ChunkResult(n, *prep.chunk_range(n), "done") for n in range(10)}
        assert s.status(0.0)["state"] == "complete"
    asyncio.run(go())


def test_trozo_fallido(tmp_path):
    async def go():
        prep, fake = make_prep(tmp_path), Fake(fail={2})
        s = mk(prep, tmp_path, fake)
        evs = await drain(s.register("a", 0.0))
        errs = [e for e in evs if e["type"] == "error"]
        assert errs == [{"type": "error", "code": "chunk_failed", "retryable": True,
                         "message": "No s'ha pogut descriure un tram del vídeo", "range": [60.0, 90.0]}]
        assert fake.calls.count(2) == 1 and sorted(fake.calls) == list(range(10))
        assert s.failed_chunks == {2} and evs[-1] == {"type": "complete", "segments": 9}
    asyncio.run(go())


def test_cache_no_se_reprocesa(tmp_path, monkeypatch):
    async def go():
        prep, fake = make_prep(tmp_path), Fake()

        def fake_load(p, n, params, cache_dir=None):
            if n in (0, 1):
                return chunks.ChunkResult(n, *p.chunk_range(n), "done")
            return None
        monkeypatch.setattr(scheduler.chunks, "load_chunk", fake_load)
        s = mk(prep, tmp_path, fake)
        await drain(s.register("a", 0.0))
        assert s.trace == list(range(2, 10))
    asyncio.run(go())


def test_se_quita_del_registro(tmp_path):
    async def go():
        prep, fake = make_prep(tmp_path), Fake(delay=0.01)
        kw = dict(steps=None, params={}, cache_dir=tmp_path, process_fn=fake)
        s1 = scheduler.get_scheduler(prep, **kw)
        q = s1.register("a", 0.0)
        await drain(q)
        # un cliente tardío recibe complete al instante
        q2 = s1.register("b", 0.0)
        assert (await asyncio.wait_for(q2.get(), 1))["type"] == "complete"
        s1.unregister("a")
        assert scheduler.get_scheduler(prep, **kw) is s1  # aún queda b
        s1.unregister("b")
        await asyncio.sleep(0.05)
        assert scheduler.get_scheduler(prep, **kw) is not s1
    asyncio.run(go())
