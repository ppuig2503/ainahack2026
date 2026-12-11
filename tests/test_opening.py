"""Engine v2: descripción inicial (apertura en t=0)."""

import asyncio
from pathlib import Path

from backend.app import chunks
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.opening import add_opening
from backend.app.pipeline.vision import _frame_times

SHOTS = [Shot(0.0, 8.0), Shot(8.0, 30.0)]
ING = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 30.0, SHOTS)


def test_inserts_opening_when_first_gap_is_late():
    gaps = [Gap(3.0, 6.0, SHOTS[0], None, 0)]
    out = add_opening(gaps, ING)
    assert len(out) == 2 and out[0].opening and out[0].start == 0.0 and out[0].shot == SHOTS[0]
    assert not out[1].opening and out[1] == gaps[0]


def test_merges_first_gap_when_it_starts_early():
    gaps = [Gap(0.4, 5.0, SHOTS[0], None, 0), Gap(9.0, 12.0, SHOTS[1], SHOTS[0], 1)]
    out = add_opening(gaps, ING)
    assert len(out) == 2 and out[0].opening and (out[0].start, out[0].end) == (0.0, 5.0)
    assert not out[1].opening


def test_opening_without_gaps_and_frames_from_first_shot():
    out = add_opening([], ING)
    assert len(out) == 1 and out[0].opening
    assert all(0.0 <= t <= 3.0 for t in _frame_times(out[0]))


def test_opening_decision_skips_decide(monkeypatch, tmp_path):
    called = []
    steps = orch.offline_steps()
    steps.decide = lambda *a: called.append(a) or None
    gap = add_opening([], ING)[0]
    dec = asyncio.run(orch._decide(steps, gap, stubs.vision_stub(gap), "", None, {}, [False], 0))
    assert not called
    assert (dec.describe, dec.importance, dec.review, dec.confidence, dec.tipo) == (True, 3, False, 1.0, "escena")


def test_gap_serialization_keeps_flag():
    g = add_opening([], ING)[0]
    assert chunks._gap_from(chunks._gap_to(g)).opening is True
    old = chunks._gap_to(Gap(1.0, 3.0, SHOTS[0], None, 0))
    old.pop("opening")
    assert chunks._gap_from(old).opening is False


def test_chunk_zero_contains_opening(tmp_path):
    (tmp_path / "fake.mp4").write_bytes(b"x")
    gaps = add_opening([Gap(5.0, 8.0, SHOTS[0], None, 0), Gap(40.0, 44.0, SHOTS[1], SHOTS[0], 1)],
                       IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 60.0, SHOTS))
    prep = chunks.Prepared("fake", tmp_path / "fake.mp4", 60.0, ING, gaps, "", 30.0)
    assert [g.opening for g in prep.gaps_in(0)] == [True, False]
    steps = orch.offline_steps()
    res = asyncio.run(chunks.process_chunk(prep, 0, steps=steps, params=chunks.params(prep, steps, 2.0),
                                           cache_dir=tmp_path))
    assert res.status == "done" and res.segments[0].start == 0.0
