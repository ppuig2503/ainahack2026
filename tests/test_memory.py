"""Escenas por lugar y memoria de personajes (sin red)."""

import asyncio
from pathlib import Path

from backend.app import chunks
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs, write as write_mod
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.memory import VideoMemory
from backend.app.pipeline.vision import VisionResult

SHOT = Shot(0.0, 100.0)


def gaps(*starts, opening_first=False):
    return [Gap(s, s + 4.0, SHOT, None, 0, opening=(opening_first and i == 0)) for i, s in enumerate(starts)]


def make_steps(places, differ=None, merge=None, calls=None):
    """Visión con lugar/personas por hueco (según gap.start); decide dice 'no describir'."""
    def vision(video, gap, context, frames_dir):
        place, people = places[gap.start]
        return VisionResult(description="A scene", place=place, people=people)

    def decide(gap, vis, context="", prev=None):
        return Decision(describe=False, review=False, mode="duck", confidence=1.0, importance=0, tipo="res")

    def speak(text, max_seconds):
        return stubs.AudioResult(stubs.silent_wav(0.1), 1.0, 1.0, text)

    def write(vis, dec, budget):
        if calls is not None:
            calls.append(dec)
        return "Frase."

    return orch.Steps(vision, decide, write, speak, places_differ=differ, merge_cast=merge)


def run_gaps(steps, gs, memory=None, tmp=Path("/tmp")):
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [SHOT])
    return asyncio.run(orch.process_gaps(ing, gs, steps, cache_dir=tmp, memory=memory))


def test_same_string_is_same_place_without_asking(tmp_path):
    asked = []
    steps = make_steps({1.0: ("Classroom", []), 10.0: ("classroom ", [])},
                       differ=lambda a, b: asked.append((a, b)) or True)
    mem = VideoMemory()
    results, _ = run_gaps(steps, gaps(1.0, 10.0), mem, tmp_path)
    assert asked == [] and results == [] and mem.place == "Classroom"


def test_different_string_asks_and_flags_new_scene(tmp_path):
    for answer in (True, False):
        calls = []
        steps = make_steps({1.0: ("school classroom", []), 10.0: ("living room", [])},
                           differ=lambda a, b, ans=answer: ans, calls=calls)
        mem = VideoMemory()
        results, _ = run_gaps(steps, gaps(1.0, 10.0), mem, tmp_path)
        if answer:  # lugar distinto: se fuerza describir, importancia >= 2
            assert len(results) == 1 and results[0][3].new_scene and results[0][3].importance >= 2
            assert mem.place == "living room"
        else:
            assert results == [] and mem.place == "school classroom"


def test_opening_seeds_memory(tmp_path):
    steps = make_steps({0.0: ("kitchen", ["bald man in grey shirt"])},
                       merge=lambda cast, new: [*cast, "l'home de la camisa grisa"])
    mem = VideoMemory()
    results, _ = run_gaps(steps, gaps(0.0, opening_first=True), mem, tmp_path)
    assert mem.place == "kitchen" and mem.cast == ["l'home de la camisa grisa"]
    assert mem.seen == ["bald man in grey shirt"]
    assert results[0][3].cast == mem.cast and not results[0][3].new_scene


def test_known_people_do_not_call_merge_again(tmp_path):
    merges = []
    steps = make_steps({0.0: ("kitchen", ["a man"]), 10.0: ("kitchen", ["a man"])},
                       merge=lambda c, n: merges.append(n) or ["l'home"])
    mem = VideoMemory()
    run_gaps(steps, gaps(0.0, 10.0, opening_first=True), mem, tmp_path)
    assert len(merges) == 1


def test_cast_reaches_write_prompt():
    vis = VisionResult(description="A man sits", people=["bald man in grey shirt"], place="living room")
    dec = Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=2, tipo="accio",
                   new_scene=True, cast=["l'home de la camisa grisa"])
    user = write_mod.build_prompt(vis, dec, 12)[-1]["content"]
    assert "«l'home de la camisa grisa»" in user and "bald man in grey shirt" in user
    assert "comença la frase pel lloc" in user and "living room" in user
    plain = write_mod.build_prompt(vis, dec.model_copy(update={"new_scene": False, "cast": []}), 12)[-1]["content"]
    assert "comença la frase" not in plain and "Personatges" not in plain


def test_memory_roundtrip_and_chunk_carry(tmp_path):
    mem = VideoMemory("kitchen", ["l'home"], ["a man"])
    assert VideoMemory.from_json(mem.to_json()) == mem

    (tmp_path / "fake.mp4").write_bytes(b"x")
    shots = [Shot(0.0, 100.0)]
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 70.0, shots)
    gs = [Gap(5.0, 9.0, shots[0], None, 0, opening=True), Gap(40.0, 44.0, shots[0], None, 0)]
    prep = chunks.Prepared("fake", tmp_path / "fake.mp4", 70.0, ing, gs, "", 30.0)
    seen = []
    steps = make_steps({5.0: ("kitchen", ["a man"]), 40.0: ("kitchen", ["a man"])},
                       merge=lambda c, n: ["l'home"], calls=seen)
    steps.decide = lambda gap, vis, context="", prev=None: Decision(
        describe=True, review=False, mode="duck", confidence=1, importance=2, tipo="accio")
    p = chunks.params(prep, steps, 2.0)
    asyncio.run(chunks.process_chunk(prep, 0, steps=steps, params=p, cache_dir=tmp_path))
    assert chunks.load_chunk(prep, 0, p, tmp_path).memory["cast"] == ["l'home"]
    asyncio.run(chunks.process_chunk(prep, 1, steps=steps, params=p, cache_dir=tmp_path))
    assert seen[-1].cast == ["l'home"]  # el trozo 1 parte de la memoria del 0
    assert chunks._memory_before(prep, 2, p, tmp_path).place == "kitchen"
    assert chunks._memory_before(prep, 0, p, tmp_path) == VideoMemory()
