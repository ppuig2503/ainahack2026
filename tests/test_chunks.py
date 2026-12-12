"""B2: procesado por trozos con caché (todo sin red: pasos simulados, ingesta y VAD locales)."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from backend.app import chunks
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot

ROOT = Path(__file__).resolve().parents[1]
CLIPS = ["minut_felic_1.mp4", "minut_felic_3.mp4", "minut_felic_1.mp4"]


@pytest.mark.parametrize("path", ["/home/user/My Video/clip.mp4", r"C:\Users\Jane Doe\clip.mp4",
                                  r"\\server\share\My Video\clip.mp4"])
def test_short_error_hides_absolute_paths(path):
    message = chunks._short_error(RuntimeError(f"failed at {path}"))
    assert message.startswith("RuntimeError:")
    assert path not in message
    assert "Jane Doe" not in message and "My Video" not in message


@pytest.fixture(scope="session")
def long_video(tmp_path_factory):
    """Vídeo de más de 2 minutos (concatena tres clips de demo); vive fuera del repo."""
    out = tmp_path_factory.mktemp("longvideo") / "largo.mp4"
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    for c in CLIPS:
        cmd += ["-i", str(ROOT / "data/videos" / c)]
    vf = ";".join(f"[{i}:v]scale=320:240,setsar=1,fps=25[v{i}];[{i}:a]aresample=16000,"
                  f"aformat=channel_layouts=mono[a{i}]" for i in range(3))
    cat = "".join(f"[v{i}][a{i}]" for i in range(3)) + "concat=n=3:v=1:a=1[v][a]"
    cmd += ["-filter_complex", f"{vf};{cat}", "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", "35", "-c:a", "aac", "-b:a", "48k", str(out)]
    subprocess.run(cmd, check=True)
    return out


class Counted:
    """Pasos simulados que cuentan sus llamadas."""

    def __init__(self):
        self.calls = {"vision": 0, "decide": 0, "write": 0, "speak": 0}
        base = orch.offline_steps()

        def wrap(name, fn):
            def inner(*a, **k):
                self.calls[name] += 1
                return fn(*a, **k)
            return inner

        self.steps = orch.Steps(wrap("vision", base.vision), wrap("decide", base.decide),
                                wrap("write", base.write), wrap("speak", base.speak), None, base.stubbed)

    @property
    def total(self):
        return sum(self.calls.values())


def run_all(video, cache_dir, steps, min_gap=2.0, order=None):
    async def go():
        prep = await chunks.prepare("largo", video, min_gap=min_gap, steps=steps, cache_dir=cache_dir)
        p = chunks.params(prep, steps, min_gap)
        for n in order(prep.n_chunks) if order else range(prep.n_chunks):
            await chunks.process_chunk(prep, n, steps=steps, params=p, cache_dir=cache_dir)
        return prep, p

    return asyncio.run(go())


def check_segments(prep, segs):
    assert [s.start for s in segs] == sorted(s.start for s in segs)
    assert len({s.id for s in segs}) == len(segs)
    for a, b in zip(segs, segs[1:]):
        assert a.end <= b.start
    for s in segs:
        assert 0 <= s.start < s.end <= prep.duration


def test_all_chunks_and_determinism(long_video, tmp_path):
    steps = orch.offline_steps()
    prep, p = run_all(long_video, tmp_path / "a", steps)
    assert prep.duration > 120 and prep.n_chunks >= 4
    results = [chunks.load_chunk(prep, n, p, tmp_path / "a") for n in range(prep.n_chunks)]
    assert all(r is not None and r.status == "done" for r in results)
    segs = chunks.cached_segments(prep, p, tmp_path / "a")
    assert segs
    check_segments(prep, segs)
    assert all((tmp_path / "a" / "largo" / f"{s.id}.wav").is_file() for s in segs)

    prep2, p2 = run_all(long_video, tmp_path / "b", steps, order=lambda n: reversed(range(n)))
    assert chunks.cached_segments(prep2, p2, tmp_path / "b") == segs


def test_cache_and_min_gap_invalidation(long_video, tmp_path, monkeypatch):
    counted = Counted()
    counters = {"ingest": 0, "find_gaps": 0}
    for name in counters:
        real = getattr(chunks, name)

        def wrapper(*a, _n=name, _real=real, **k):
            counters[_n] += 1
            return _real(*a, **k)

        monkeypatch.setattr(chunks, name, wrapper)

    run_all(long_video, tmp_path, counted.steps)
    assert counted.total > 0 and counters == {"ingest": 1, "find_gaps": 1}
    first = (dict(counted.calls), dict(counters))

    run_all(long_video, tmp_path, counted.steps)
    assert (counted.calls, counters) == first  # todo sale de la caché

    run_all(long_video, tmp_path, counted.steps, min_gap=3.0)
    assert counters["find_gaps"] == 2 and counted.total > sum(first[0].values())


def test_failed_chunk_is_isolated_and_retried(long_video, tmp_path, monkeypatch):
    steps = orch.offline_steps()
    prep, p = run_all(long_video, tmp_path, steps)  # primera pasada para elegir un trozo con segmentos
    k = next(n for n in range(prep.n_chunks) if chunks.load_chunk(prep, n, p, tmp_path).segments)
    out = tmp_path / "largo"
    files = {f: f.stat().st_mtime_ns for f in out.rglob("*") if f.is_file()}
    before = chunks.cached_segments(prep, p, tmp_path)

    # Borra solo el trozo k y lo hace fallar; los demás no deben tocarse.
    (out / "chunks" / f"{k}.json").unlink()
    real = chunks.process_gaps

    async def boom(ing, gaps, *a, **kw):
        if gaps and prep.chunk_of(gaps[0].start) == k:
            raise RuntimeError(f"fallo simulado en {out}/frames/x.jpg")
        return await real(ing, gaps, *a, **kw)

    monkeypatch.setattr(chunks, "process_gaps", boom)
    res = asyncio.run(chunks.process_chunk(prep, k, steps=steps, params=p, cache_dir=tmp_path))
    assert res.status == "failed" and "RuntimeError" in res.error and str(tmp_path) not in res.error
    assert chunks.load_chunk(prep, k, p, tmp_path).status == "failed"
    for n in range(prep.n_chunks):
        if n != k:
            assert chunks.load_chunk(prep, n, p, tmp_path).status == "done"
    for f, mtime in files.items():
        if f != out / "chunks" / f"{k}.json" and f.name != f"{k}.json":
            assert f.stat().st_mtime_ns == mtime, f
    assert [s for s in chunks.cached_segments(prep, p, tmp_path)] == [s for s in before if prep.chunk_of(s.start) != k]

    monkeypatch.setattr(chunks, "process_gaps", real)
    res = asyncio.run(chunks.process_chunk(prep, k, steps=steps, params=p, cache_dir=tmp_path))
    assert res.status == "done" and chunks.cached_segments(prep, p, tmp_path) == before


def test_pause_end_clamped_to_next_gap_in_next_chunk(tmp_path):
    shots = [Shot(0.0, 70.0)]
    gaps = [Gap(10.0, 14.0, shots[0], None, 0), Gap(28.0, 29.5, shots[0], None, 0),
            Gap(31.0, 35.0, shots[0], None, 0)]
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 70.0, shots)
    (tmp_path / "fake.mp4").write_bytes(b"x")
    prep = chunks.Prepared("fake", tmp_path / "fake.mp4", 70.0, ing, gaps, "", 30.0)
    assert prep.n_chunks == 3 and prep.chunk_range(2) == (60.0, 70.0)
    assert [prep.chunk_of(t) for t in (0, 29.99, 30, 69, 99)] == [0, 0, 1, 2, 2]
    assert [g.start for g in prep.gaps_in(0)] == [10.0, 28.0] and prep.next_gap_start(gaps[1]) == 31.0
    assert prep.next_gap_start(gaps[2]) is None

    def speak(text, max_seconds):  # 10 s si el hueco es de 4 s o es una pausa; 0,5 s si no
        long = max_seconds is None or max_seconds == 4.0
        return stubs.AudioResult(stubs.silent_wav(0.1), 10.0 if long else 0.5, 1.0, text)

    def decide(gap, vis, context="", prev=None):
        return stubs.decide_stub(gap, vis).model_copy(update={"importance": 3 if gap.start == 10.0 else 1})

    steps = orch.Steps(orch._stub_vision, decide, stubs.write, speak, None, ["x"])
    p = chunks.params(prep, steps, 2.0)
    res = asyncio.run(chunks.process_chunk(prep, 0, steps=steps, params=p, cache_dir=tmp_path))
    assert res.status == "done"
    assert [(s.id, s.start, s.end) for s in res.segments] == [("ad-10.00", 10.0, 20.0), ("ad-28.00", 28.0, 28.5)]
    assert json.loads((tmp_path / "fake" / "chunks" / "0.json").read_text())["status"] == "done"


def test_tiny_tail_joins_last_chunk(tmp_path):
    from backend.app.chunks import Prepared
    from backend.app.pipeline.ingest import IngestResult

    ing = IngestResult("v", tmp_path / "v.mp4", tmp_path / "a.wav", 180.001, [])
    prep = Prepared("v", tmp_path / "v.mp4", 180.001, ing, [], "", 30.0)
    assert prep.n_chunks == 6 and prep.chunk_range(5) == (150.0, 180.001)
    assert prep.chunk_of(180.0) == 5
    prep2 = Prepared("v", tmp_path / "v.mp4", 181.0, ing, [], "", 30.0)
    assert prep2.n_chunks == 7
