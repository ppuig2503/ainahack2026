"""Motor de eventos: JSON de Gemini, ENGINE_MODE, trozos con eventos pendientes y pausas (sin red)."""

import asyncio
import json
from pathlib import Path

import pytest

from backend.app import config
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.event_engine import event_vision, split_windows
from backend.app.pipeline.events import Event, build_events_prompt, parse_events
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.memory import VideoMemory

SHOT = Shot(0.0, 100.0)
WINDOW = (0.0, 30.0)


def raw(*items):
    return json.dumps({"events": list(items)})


def item(t, desc="A man opens a door", imp=2, **kw):
    return {"t": t, "description": desc, "on_screen_text": "", "importance": imp, "place": "kitchen",
            "people": [], **kw}


def test_parse_events_sorted_clamped_and_validated():
    got = parse_events(raw(item(12, "b"), item(3, "a", imp=9), item(99, "late"), item(5, "  "),
                           {"description": "no t"}, item(7, "c", on_screen_text="ab", people=["  a man ", ""])), WINDOW)
    assert [e.description for e in got] == ["a", "c", "b"]
    assert got[0].importance == 3 and got[1].on_screen_text == "" and got[1].people == ("a man",)


def test_parse_events_limit_keeps_most_important():
    items = [item(i, f"e{i}", imp=i % 4) for i in range(10)]
    got = parse_events(raw(*items), WINDOW, limit=3)
    assert len(got) == 3 and all(e.importance == 3 or e.t >= 6 for e in got)
    assert [e.t for e in got] == sorted(e.t for e in got)


@pytest.mark.parametrize("bad", ["not json", '"x"', '{"events": 3}'])
def test_parse_events_rejects_bad_json(bad):
    with pytest.raises(ValueError):
        parse_events(bad, WINDOW)


def test_parse_events_accepts_bare_list():
    assert len(parse_events(json.dumps([item(1)]), WINDOW)) == 1


def test_prompt_has_rules_and_dialogue():
    p = build_events_prompt(WINDOW, "[0:03] hola")
    assert "Never identify" in p and "[0:03] hola" in p and "at most 6" in p


def test_event_roundtrip_and_vision_merge():
    e = Event(1.0, "A man enters", "TITLE", 3, "kitchen", ("man",), True)
    assert Event.from_dict(e.to_dict()) == e
    v = event_vision((e, Event(2.0, "He sits.", "", 2, "hall", ("man", "woman"))))
    assert v.description == "A man enters. He sits." and v.on_screen_text == "TITLE"
    assert v.place == "hall" and v.people == ["man", "woman"]


def test_split_windows():
    assert split_windows((0, 30)) == [(0, 30)]
    assert split_windows((0, 56.668)) == [(0, 28.334), (28.334, 56.668)]
    assert len(split_windows((30, 60))) == 1


# --- integración con pasos simulados -----------------------------------------------------

ING = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [SHOT])


def make_steps(windows_events, spoken=None, seconds=1.0, fail_windows=(), vision_calls=None):
    """windows_events: {inicio de ventana: [Event]}; `spoken` recoge las descripciones que llegan a write."""
    def events(video, window, mids, dialogue, frames_dir):
        if window[0] in fail_windows:
            raise RuntimeError("boom")
        return windows_events.get(window[0], [])

    def vision(video, gap, context, frames_dir):
        if vision_calls is not None:
            vision_calls.append(gap.start)
        return stubs.vision_stub(gap)

    def decide(gap, vis, context="", prev=None):
        return stubs.decide_stub(gap, vis).model_copy(update={"review": False, "importance": 2})

    def write(vis, dec, budget):
        if spoken is not None:
            spoken.append((vis.description, budget))
        return "Frase d'exemple."

    def speak(text, max_seconds):
        return stubs.AudioResult(stubs.silent_wav(0.1), seconds, 1.0, text)

    steps = orch.Steps(vision, decide, write, speak, events=events)
    return steps


def gap(start, end):
    return Gap(start, end, SHOT, None, 0, look_from=max(0.0, start - 20))


def run(steps, gaps, mode="events", **kw):
    config.ENGINE_MODE = mode
    try:
        return asyncio.run(orch.process_gaps(ING, gaps, steps, cache_dir=kw.pop("tmp"), **kw))
    finally:
        config.ENGINE_MODE = "gaps"


def starts(results):
    return [(g.start, d.mode) for g, _, _, d in results]


def test_engine_mode_switch(tmp_path):
    vision_calls = []
    steps = make_steps({0.0: [Event(2.0, "A man opens a door", importance=2)]}, vision_calls=vision_calls)
    assert orch.engine_mode(steps) == "events" and config.ENGINE_MODE == "events"  # por defecto en esta rama
    old = run(steps, [gap(3, 8)], mode="gaps", tmp=tmp_path, span=WINDOW)
    assert vision_calls == [3] and starts(old[0]) == [(3, "duck")]
    vision_calls.clear()
    new = run(steps, [gap(3, 8)], mode="events", tmp=tmp_path, span=WINDOW)
    assert vision_calls == [] and starts(new[0]) == [(3, "duck")]  # nada de visión por hueco


def test_events_mode_falls_back_to_gaps_without_events_step(tmp_path):
    steps = make_steps({})
    steps.events = None
    config.ENGINE_MODE = "events"
    try:
        assert orch.engine_mode(steps) == "gaps"
    finally:
        config.ENGINE_MODE = "gaps"


def test_slot_gets_best_event_and_combination_reaches_write(tmp_path, full_path):
    spoken = []
    evs = [Event(1.0, "A woman waves.", importance=2), Event(4.0, "The door opens.", importance=3)]
    results, per_gap = run(make_steps({0.0: evs}, spoken), [gap(6, 14)], tmp=tmp_path, span=WINDOW)
    assert spoken == [("A woman waves. The door opens.", 22)]  # 8 s -> 22 palabras: se unen los dos
    assert starts(results) == [(6, "duck")]
    assert any("vision" in d for d in per_gap)  # el tiempo de la llamada de eventos se contabiliza


def test_failed_window_falls_back_to_per_gap_vision(tmp_path):
    vision_calls = []
    steps = make_steps({30.0: [Event(31.0, "A dog runs.", importance=2)]}, fail_windows=(0.0,), vision_calls=vision_calls)
    results, _ = run(steps, [gap(3, 8), gap(33, 38)], tmp=tmp_path, span=(0.0, 60.0))
    assert vision_calls == [3]
    assert [s for s, _ in starts(results)] == [3, 33]


def test_opening_keeps_old_path_and_covers_first_events(tmp_path):
    opening = Gap(0.0, 3.0, SHOT, None, 0, opening=True)
    spoken = []
    steps = make_steps({0.0: [Event(1.0, "Covered by the opening.", importance=3),
                              Event(10.0, "A man walks in.", importance=2)]}, spoken)
    results, _ = run(steps, [opening, gap(12, 18)], tmp=tmp_path, span=WINDOW)
    assert [g.opening for g, *_ in results] == [True, False]
    assert [d for d, _ in spoken if "opening" in d.lower()] == []


def test_pending_events_carry_over_to_next_chunk(tmp_path):
    memory = VideoMemory()
    steps = make_steps({0.0: [Event(27.0, "A car arrives.", importance=2)]})
    results, _ = run(steps, [], tmp=tmp_path, span=WINDOW, memory=memory, carry=True)
    assert results == [] and [e["description"] for e in memory.pending] == ["A car arrives."]
    restored = VideoMemory.from_json(memory.to_json())
    spoken = []
    steps2 = make_steps({}, spoken)
    results, _ = run(steps2, [gap(31, 36)], tmp=tmp_path, span=(30.0, 60.0), memory=restored)
    assert spoken[0][0] == "A car arrives." and starts(results) == [(31, "duck")]
    assert restored.pending == []  # sin carry (último trozo): nada pendiente


def test_essential_event_without_slot_forces_a_pause(tmp_path):
    steps = make_steps({0.0: [Event(12.0, "A bomb explodes.", importance=3)]}, seconds=3.0)
    results, _ = run(steps, [], tmp=tmp_path, span=WINDOW, speech=[(5.0, 15.0), (20.0, 28.0)])
    assert [(g.start, d.mode) for g, _, _, d in results] == [(15.0, "pause")]
    again, _ = run(steps, [], tmp=tmp_path, span=WINDOW, speech=[(5.0, 15.0)], last_pause_end=-40.0)
    assert len(again) == 1
    blocked, _ = run(steps, [], tmp=tmp_path, span=WINDOW, speech=[(5.0, 15.0)], last_pause_end=2.0)
    assert blocked == []  # 15 - 2 < 45 s desde la última pausa


def test_scene_change_between_events_flags_new_scene(tmp_path):
    evs = [Event(1.0, "Kids in class.", importance=2, place="classroom"),
           Event(10.0, "A family eats.", importance=3, place="dining room")]
    steps = make_steps({0.0: evs})
    steps.places_differ = lambda a, b: True
    spoken = []
    steps = make_steps({0.0: evs}, spoken)
    steps.places_differ = lambda a, b: True
    run(steps, [gap(12, 20)], tmp=tmp_path, span=WINDOW)
    assert [d for d, _ in spoken] == ["A family eats."]  # la escena antigua no se une a la nueva
