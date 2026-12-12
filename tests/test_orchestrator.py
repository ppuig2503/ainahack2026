"""T14: orquestador (sin red, con ingest/huecos sintéticos) y rutas de la API."""

import asyncio
import dataclasses
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.schemas import Manifest

DURATION = 20.0
SHOTS = [Shot(0.0, 5.0), Shot(5.0, 12.0), Shot(12.0, 20.0)]
GAPS = [Gap(1.0, 4.0, SHOTS[0], None, 0), Gap(4.5, 6.5, SHOTS[1], SHOTS[0], 1),
        Gap(8.0, 11.0, SHOTS[1], SHOTS[0], 1), Gap(13.0, 19.5, SHOTS[2], SHOTS[1], 2)]


@pytest.fixture
def video(tmp_path, monkeypatch):
    path = tmp_path / "fake.mp4"
    path.write_bytes(b"not a real video")
    monkeypatch.setattr(orch, "ingest", lambda p, c=None: IngestResult("fake", Path(p), tmp_path / "a.wav",
                                                                       DURATION, SHOTS))
    monkeypatch.setattr(orch, "find_gaps", lambda wav, shots, min_gap, duration: list(GAPS))
    monkeypatch.setattr(orch, "BACKOFF", 0.0)
    monkeypatch.setattr(orch, "add_opening", lambda gaps, ing: gaps)  # la apertura se prueba en test_opening
    return path


def fake_steps(calls, vision=None, seconds=1.0):
    def speak(text, max_seconds):
        calls.append("speak")
        return stubs.AudioResult(stubs.silent_wav(0.1), seconds, 1.0, text)

    def decide(gap, vis, context="", prev=None):
        calls.append("decide")
        return stubs.decide_stub(gap, vis).model_copy(update={"review": False, "confidence": 1.7})

    return orch.Steps(vision=vision or orch._stub_vision, decide=decide, write=stubs.write, speak=speak)


def run(video, tmp_path, steps, **kw):
    return asyncio.run(orch.process(video, steps=steps, cache_dir=tmp_path / "cache", **kw))


def test_manifest_valid_and_clamped(video, tmp_path):
    m = run(video, tmp_path, fake_steps([]))
    Manifest.model_validate(m.model_dump())
    assert len(m.segments) == len(GAPS)
    for seg, gap in zip(m.segments, GAPS):
        assert seg.start == gap.start and seg.end <= gap.end  # duck: dentro del hueco
        assert seg.confidence == 1.0 and seg.review is False
        assert (tmp_path / "cache" / "fake" / Path(seg.audio_url).name).is_file()
    assert m.segments[0].audio_url == "/media/fake/ad1.wav"


def mode_steps(durations, importance):
    """Pasos con duración de audio por hueco (según el "Pla N" del texto) e importancia por inicio."""
    steps = fake_steps([])
    steps.decide = lambda gap, vis, context="", prev=None: stubs.decide_stub(gap, vis).model_copy(
        update={"importance": importance(gap.start), "review": False})
    steps.speak = lambda text, max_seconds: stubs.AudioResult(stubs.silent_wav(0.1), durations(text), 1.0, text)
    return steps


def test_fits_gives_duck(video, tmp_path):
    m = run(video, tmp_path, mode_steps(lambda t: 1.0, lambda s: 3))
    assert [s.mode for s in m.segments] == ["duck"] * len(GAPS)


def test_not_fitting_importance3_pauses_and_clamps_to_next_segment(video, tmp_path):
    seen = []
    steps = mode_steps(lambda t: 10.0 if t.startswith("Pla 0") else 0.5, lambda s: 3 if s == 1.0 else 1)
    inner_write = steps.write
    steps.write = lambda vis, dec, budget: seen.append(budget) or inner_write(vis, dec, budget)
    m = run(video, tmp_path, steps)
    assert [(s.start, s.end, s.mode) for s in m.segments][:2] == [(1.0, 4.5, "pause"), (4.5, 5.0, "duck")]
    assert orch.PAUSE_MAX_WORDS in seen  # la pausa se reescribe con el presupuesto largo


def test_second_pause_within_interval_is_dropped(video, tmp_path):
    m = run(video, tmp_path, mode_steps(lambda t: 10.0, lambda s: 3))
    assert [(s.start, s.mode) for s in m.segments] == [(1.0, "pause")]  # 1+10 s; los demás < 45 s después


def test_pause_allowed_again_after_interval(video, tmp_path):
    from backend.app.pipeline.decide import Decision

    dec = Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=3, tipo="res")
    assert orch.pause_allowed(dec, 10.0, None)
    assert not orch.pause_allowed(dec, 50.0, 10.0)
    assert orch.pause_allowed(dec, 55.0, 10.0)


def test_not_fitting_importance2_is_dropped(video, tmp_path):
    m = run(video, tmp_path, mode_steps(lambda t: 10.0, lambda s: 2))
    assert m.segments == []


def test_last_pause_end_kwarg_blocks_pause(video, tmp_path):
    steps = mode_steps(lambda t: 10.0, lambda s: 3)
    ing = IngestResult("fake", Path("fake.mp4"), tmp_path / "a.wav", DURATION, SHOTS)
    results, _ = asyncio.run(orch.process_gaps(ing, GAPS[:1], steps, cache_dir=tmp_path, last_pause_end=0.0))
    assert results == []
    results, _ = asyncio.run(orch.process_gaps(ing, GAPS[:1], steps, cache_dir=tmp_path, last_pause_end=None))
    assert [r[3].mode for r in results] == ["pause"]


def test_segment_text_is_spoken_text(video, tmp_path):
    steps = fake_steps([])
    steps.speak = lambda text, m: stubs.AudioResult(stubs.silent_wav(0.1), 1.0, 1.0, "text curt")
    m = run(video, tmp_path, steps)
    assert m.segments and all(s.text["ca"] == "text curt" for s in m.segments)


def test_prev_skips_undescribed_gaps(video, tmp_path):
    prevs = {}

    def decide(gap, vis, context="", prev=None):
        prevs[gap.start] = prev
        return stubs.decide_stub(gap, vis).model_copy(update={"describe": gap.start in (1.0, 13.0)})

    steps = fake_steps([])
    steps.decide = decide
    run(video, tmp_path, steps)
    assert prevs[1.0] is None
    assert prevs[4.5].end == GAPS[0].end and prevs[8.0].end == GAPS[0].end
    assert prevs[13.0].end == GAPS[0].end
    assert prevs[4.5].text.startswith("Pla 0")


def test_second_call_hits_cache(video, tmp_path):
    calls = []
    run(video, tmp_path, fake_steps(calls))
    n = len(calls)
    t0 = time.perf_counter()
    m = run(video, tmp_path, fake_steps(calls))
    assert time.perf_counter() - t0 < 1.0
    assert len(calls) == n and len(m.segments) == len(GAPS)
    run(video, tmp_path, fake_steps(calls), force=True)
    assert len(calls) > n


def test_vision_failure_falls_back_to_stub(video, tmp_path):
    def broken(*args):
        raise RuntimeError("Gemini caigut")

    m = run(video, tmp_path, fake_steps([], vision=broken))
    assert m.segments and all(s.review for s in m.segments)
    assert m.segments[0].text["ca"].startswith("Pla 0")


def test_speak_failure_drops_segment(video, tmp_path):
    steps = fake_steps([])
    steps.speak = lambda text, s: (_ for _ in ()).throw(RuntimeError("Matxa caigut"))
    assert run(video, tmp_path, steps).segments == []


def test_concurrency_bounded(video, tmp_path, monkeypatch):
    monkeypatch.setattr(orch, "settings", dataclasses.replace(orch.settings, max_concurrency=2))
    lock, state = threading.Lock(), {"now": 0, "max": 0}

    def slow_vision(video, gap, context, frames_dir):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return stubs.vision_stub(gap)

    run(video, tmp_path, fake_steps([], vision=slow_vision))
    assert state["max"] == 2


def test_api_routes():
    from backend.app.main import app

    client = TestClient(app)
    assert client.post("/process", json={"video_id": "no_existeix"}).status_code == 404
    assert client.post("/process", json={"video_id": "../etc"}).status_code == 404
    r = client.get("/media/minut_felic_1/video.mp4")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert client.get("/media/no_existeix/video.mp4").status_code == 404
    dotted = "hem-de-parlar-la-familia-del-super3-ytmp4.savetube.vip"
    assert client.get(f"/media/{dotted}/video.mp4").status_code == 200
    assert client.get("/media/a..b/video.mp4").status_code == 404
    assert {v["id"] for v in client.get("/videos").json()} >= {"minut_felic_1", "minut_felic_3"}


def test_empty_write_skips_speak(video, tmp_path):
    calls = []
    steps = fake_steps(calls)
    steps.write = lambda vis, dec, budget: "  "
    m = run(video, tmp_path, steps)
    assert m.segments == []
    assert "speak" not in calls
