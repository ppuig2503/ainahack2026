"""Motor v4 «avanzado» (ENGINE_V4): cada test enciende v4 con el fixture `v4`."""

from __future__ import annotations

import pytest

from backend.app import config
from backend.app.pipeline.gaps import gaps_from_speech
from backend.app.pipeline.ingest import Shot

SHOTS = [Shot(0.0, 3.0), Shot(3.0, 8.0), Shot(8.0, 9.0), Shot(9.0, 12.0)]


def spans(gaps):
    return [(g.start, g.end) for g in gaps]


# --- 1. entrada tras el diálogo y margen de cola -------------------------------------------

def test_gaps_lead_in_and_tail(v4):
    gaps = gaps_from_speech([(0.5, 2.0), (6.5, 9.5)], SHOTS, 12.0, min_gap=2.0)
    # el primero (tras voz, a 2,0 s) entra 0,3 s tarde y acaba 0,1 s antes; el último acaba con el vídeo: sin cola
    assert spans(gaps) == [(2.3, 6.4), (9.8, 12.0)]


def test_gaps_margins_never_below_min_effective(v4):
    gaps = gaps_from_speech([(0.0, 2.0), (3.2, 9.0)], SHOTS, 12.0, min_gap=1.2)
    # 1,2 s brutos: entrada min(0,3, 0,2/2) = 0,1; cola min(0,1, 0,1/2) = 0,05 -> 1,05 s >= 1,0
    assert spans(gaps)[0] == (2.1, 3.15)
    short = gaps_from_speech([(0.0, 2.0), (2.9, 9.0)], SHOTS, 12.0, min_gap=0.5)
    assert spans(short)[0] == (2.0, 2.9)  # ya era menor que AD_MIN_EFFECTIVE_SECONDS: intacto


def test_gaps_min_gap_on_raw_duration(v4):
    gaps = gaps_from_speech([(0.0, 2.0), (3.2, 9.0)], SHOTS, 12.0)  # min_gap por defecto: 1,2 s con v4
    assert len(gaps) == 2 and gaps[0].duration < 1.2


def test_gaps_start_of_video_untouched(v4):
    gaps = gaps_from_speech([(4.0, 6.0)], SHOTS, 12.0, min_gap=2.0)
    assert spans(gaps)[0] == (0.0, 4.0)  # empieza en t=0 sin voz antes: la apertura no cambia
    gaps = gaps_from_speech([(0.0, 0.5), (4.0, 6.0)], SHOTS, 12.0, min_gap=2.0)
    assert spans(gaps)[0] == (0.5, 4.0)  # antes de OPENING_MERGE_SECONDS: será la apertura, sin márgenes


def test_gaps_v3_unchanged():
    assert not config.ENGINE_V4
    gaps = gaps_from_speech([(0.5, 2.0), (6.5, 9.5)], SHOTS, 12.0)
    assert spans(gaps) == [(2.0, 6.5), (9.5, 12.0)]


def test_min_gap_and_version(v4):
    from backend.app.pipeline.orchestrator import pipeline_version
    assert config.min_gap() == 1.2 and pipeline_version() == 16


def test_min_gap_and_version_v3():
    from backend.app.pipeline.orchestrator import pipeline_version
    assert config.min_gap() == 2.0 and pipeline_version() == 14


# --- 2. presupuesto a 3 palabras/s y etiqueta en huecos cortos -----------------------------

from backend.app.pipeline import write as write_mod  # noqa: E402
from backend.app.pipeline.decide import Decision  # noqa: E402
from backend.app.pipeline.gaps import Gap  # noqa: E402
from backend.app.pipeline.vision import VisionResult  # noqa: E402


def make_gap(duration):
    return Gap(20.0, 20.0 + duration, Shot(0.0, 40.0), None, 0)


def make_decision(**kw):
    return Decision(describe=True, review=False, mode="duck", confidence=0.9, importance=2, tipo="accio", **kw)


def test_budget_three_words_per_second(v4):
    assert write_mod.budget_words(make_gap(5.0), "duck") == 15
    assert write_mod.budget_words(make_gap(2.0), "duck") == 6
    assert write_mod.budget_words(make_gap(1.2), "duck") == 3
    assert write_mod.budget_words(make_gap(1.5), "duck") == 4
    assert write_mod.budget_words(make_gap(0.4), "duck") == 2
    assert write_mod.budget_words(make_gap(1.2), "pause") == config.PAUSE_MAX_WORDS


def test_budget_v3_unchanged():
    assert write_mod.budget_words(make_gap(5.0), "duck") == 13
    assert write_mod.budget_words(make_gap(0.1), "duck") == 1


def test_slot_words_three_per_second(v4):
    from backend.app.pipeline.scheduler_ad import Slot, slot_words
    assert slot_words(Slot(0, 5)) == 15


def test_short_budget_uses_label_prompt(v4):
    msgs = write_mod.build_prompt(VisionResult(description="Laura enters"), make_decision(), 3, ("la Laura",))
    content = msgs[-1]["content"]
    assert "etiqueta de 2 a 3 paraules" in content and "Entra la Laura." in content
    assert "la Laura" in content and write_mod.NAMES_SYSTEM_EXTRA in msgs[0]["content"]


def test_label_prompt_only_with_v4():
    content = write_mod.build_prompt(VisionResult(description="Laura enters"), make_decision(), 3)[-1]["content"]
    assert "etiqueta" not in content


# --- 4. lugar solo al cambiar de escena ----------------------------------------------------

def test_known_place_and_style_lines(v4):
    vis = VisionResult(description="A man sits down", place="kitchen")
    same = write_mod.build_prompt(vis, make_decision(), 10)[-1]["content"]
    assert write_mod.V4_KNOWN_PLACE_LINE.strip() in same and write_mod.V4_STYLE_LINE.strip() in same
    new = write_mod.build_prompt(vis, make_decision(new_scene=True), 10)[-1]["content"]
    assert write_mod.V4_KNOWN_PLACE_LINE.strip() not in new and "L'escena canvia" in new
    assert write_mod.V4_STYLE_LINE.strip() in new


def test_no_style_lines_in_v3():
    vis = VisionResult(description="A man sits down", place="kitchen")
    content = write_mod.build_prompt(vis, make_decision(), 10)[-1]["content"]
    assert write_mod.V4_KNOWN_PLACE_LINE.strip() not in content and write_mod.V4_STYLE_LINE.strip() not in content


def test_story_prompt_rule(v4):
    from backend.app.pipeline import story
    assert story.V4_TEXT_CA_RULE in story.build_story_prompt((0.0, 30.0)) and story.story_version() == 5


# --- 3. tipo de evento ---------------------------------------------------------------------

import json  # noqa: E402

from backend.app.pipeline import events as events_mod  # noqa: E402
from backend.app.pipeline.events import Event, parse_events  # noqa: E402


def test_kind_parse_and_from_dict():
    raw = json.dumps({"events": [
        {"t": 1, "description": "A man smiles", "on_screen_text": "", "importance": 2, "place": "", "people": [],
         "kind": "Reaction"},
        {"t": 2, "description": "A room", "on_screen_text": "", "importance": 1, "place": "", "people": [],
         "kind": ""},
        {"t": 3, "description": "A man leaves", "on_screen_text": "", "importance": 1, "place": "", "people": []},
    ]})
    assert [e.kind for e in parse_events(raw, (0.0, 10.0))] == ["reaction", "action", "action"]
    old = {"t": 1.0, "description": "x", "importance": 2}
    assert Event.from_dict(old).kind == "action"
    e = Event(1.0, "x", importance=2, kind="place")
    assert Event.from_dict(e.to_dict()) == e
    assert Event.from_dict({**e.to_dict(), "kind": "nonsense"}).kind == "action"


def test_event_schema_and_prompt_with_kind(v4):
    item = events_mod.event_schema()["properties"]["events"]["items"]
    assert "" not in item["properties"]["kind"]["enum"] and "kind" in item["required"]
    assert "Prefer actions and brief visible reactions" in events_mod.build_events_prompt((0.0, 10.0))
    from backend.app.pipeline.events_video import build_video_prompt
    assert "Prefer actions and brief visible reactions" in build_video_prompt((0.0, 10.0))


def test_event_schema_and_prompt_v3():
    assert events_mod.event_schema() is events_mod.EVENT_SCHEMA
    assert "kind" not in events_mod.EVENT_SCHEMA["properties"]["events"]["items"]["properties"]
    assert "Prefer actions" not in events_mod.build_events_prompt((0.0, 10.0))


# --- 3 y 5. planificador: tipo, umbral de acción, densidad y cobertura ---------------------

from backend.app.pipeline.scheduler_ad import Slot, schedule, split_long_slots  # noqa: E402

BUSY = (45.0, 50.0, 55.0, 60.0, 65.0, 70.0)  # 6 AD en el último minuto: entre objetivo (5) y tope (8)
FULL = (42.0, 47.0, 52.0, 57.0, 62.0, 67.0, 72.0, 77.0)  # 8 AD: tope


def ev(t, imp, desc=None, kind="action"):
    return Event(t, desc or f"e{t}", importance=imp, kind=kind)


def names(plan):
    return [(a.slot.start, [e.description for e in a.events]) for a in plan.assignments]


def test_kind_breaks_ties(v4):
    plan = schedule([ev(98, 2, "act"), ev(99, 2, "look", kind="appearance")], [Slot(100, 103)],
                    last_said=95, recent=BUSY)
    assert names(plan) == [(100, ["act"])]


def test_kind_ignored_in_v3():
    plan = schedule([ev(98, 2, "act"), ev(99, 2, "look", kind="appearance")], [Slot(100, 103)])
    assert names(plan) == [(100, ["look"])]  # a igualdad, el más reciente


def test_low_importance_action_threshold(v4):
    slot = [Slot(100, 102.5)]
    assert names(schedule([ev(99, 1, "act")], slot, last_said=95, recent=BUSY)) == [(100, ["act"])]
    assert schedule([ev(99, 1, "obj", kind="object")], slot, last_said=95, recent=BUSY).assignments == []
    assert schedule([ev(99, 1, "act")], [Slot(100, 101.5)], last_said=95, recent=BUSY).assignments == []


def test_low_density_relaxes(v4):
    slot = [Slot(100, 101.5)]
    plan = schedule([ev(99, 1, "obj", kind="object")], slot, last_said=95, recent=())
    assert names(plan) == [(100, ["obj"])]  # 0 AD en el último minuto < 5: cualquier hueco


def test_coverage_relaxes(v4):
    slot = [Slot(100, 101.5)]
    assert schedule([ev(99, 1, "obj", kind="object")], slot, last_said=70, recent=BUSY).assignments == []
    assert len(schedule([ev(99, 1, "obj", kind="object")], slot, last_said=59, recent=BUSY).assignments) == 1


def test_density_cap(v4):
    slot = [Slot(100, 106)]
    assert schedule([ev(99, 1, "act")], slot, last_said=95, recent=FULL).assignments == []
    assert names(schedule([ev(99, 2, "imp")], slot, last_said=95, recent=FULL)) == [(100, ["imp"])]


def test_density_counts_assignments_of_this_call(v4):
    evs = [ev(10 + 5 * k, 2, f"a{k}") for k in range(10)] + [ev(63, 1, "low", kind="object")]
    slots = [Slot(11 + 5 * k, 13 + 5 * k) for k in range(10)] + [Slot(64, 65.5)]
    plan = schedule(evs, slots, last_said=0)
    assert "low" not in [d for _, ds in names(plan) for d in ds]  # 10 AD en el último minuto: tope


# --- 6. huecos largos encadenados ----------------------------------------------------------

def test_split_long_slot_with_breath(v4):
    out = split_long_slots([Slot(10, 30)], [11, 18, 19, 29, 40])
    assert [(s.start, s.end) for s in out] == [(10, 18), (18.3, 30)]
    assert [(s.start, s.end) for s in split_long_slots([Slot(0, 20)], [])] == [(0, 10), (10.3, 20)]
    assert split_long_slots([Slot(0, 12)], []) == [Slot(0, 12)]
    keep = [Slot(0, 7.9), Slot(20, 20, pause=True)]
    assert split_long_slots(keep, [4]) == keep


# --- integración con el motor de eventos ---------------------------------------------------

import asyncio  # noqa: E402
from pathlib import Path  # noqa: E402

from backend.app.pipeline import orchestrator as orch  # noqa: E402
from backend.app.pipeline import stubs  # noqa: E402
from backend.app.pipeline.event_engine import _enforce_coverage  # noqa: E402
from backend.app.pipeline.ingest import IngestResult  # noqa: E402
from backend.app.pipeline.scheduler_ad import Assignment  # noqa: E402


def make_steps(windows_events, describe=True):
    def events(video, window, mids, dialogue, frames_dir):
        return windows_events.get(window[0], [])

    def decide(gap, vis, context="", prev=None):
        return stubs.decide_stub(gap, vis).model_copy(update={"review": False, "importance": 2, "describe": describe})

    def speak(text, max_seconds):
        return stubs.AudioResult(stubs.silent_wav(0.1), 1.0, 1.0, text)

    return orch.Steps(stubs.vision_stub, decide, lambda vis, dec, budget: "Frase d'exemple.", speak, events=events)


def run(steps, gaps, ing, tmp, monkeypatch, **kw):
    monkeypatch.setattr(config, "ENGINE_MODE", "events")
    return asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp, **kw))


def egap(start, end, shot):
    return Gap(start, end, shot, None, 0, look_from=max(0.0, start - 20))


def test_enforce_coverage_unit(v4):
    no = make_decision().model_copy(update={"describe": False, "importance": 0})
    a2 = Assignment(Slot(100, 104), (ev(99, 2),))
    a1 = Assignment(Slot(100, 104), (ev(99, 1),))
    g = make_gap(4.0)  # empieza en 20 s
    assert _enforce_coverage(no, a2, g, [], 15).describe  # densidad baja e importancia 2
    forced = _enforce_coverage(no, a2, g, [], 15)
    assert forced.review and forced.importance == 2
    assert not _enforce_coverage(no, a1, g, [], 15).describe  # importancia 1 y poco rato sin AD
    assert _enforce_coverage(no, a1, g, [], -25).describe  # 45 s sin AD
    assert not _enforce_coverage(no, a2, g, [1, 3, 5, 7, 9], 15).describe  # densidad ya en el objetivo
    pause = Assignment(Slot(100, 100, pause=True), (ev(99, 2),))
    assert not _enforce_coverage(no, pause, g, [], -100).describe


def test_coverage_overrides_decide(v4, tmp_path, monkeypatch):
    shot = Shot(0.0, 100.0)
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [shot])
    evs = {0.0: [Event(19.0, "A man opens a door", importance=2)]}
    results, _ = run(make_steps(evs, describe=False), [egap(20, 26, shot)], ing, tmp_path, monkeypatch,
                     span=(0.0, 30.0))
    assert [g.start for g, *_ in results] == [20] and results[0][3].review is True


def test_decide_still_vetoes_in_v3(tmp_path, monkeypatch):
    shot = Shot(0.0, 100.0)
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [shot])
    evs = {0.0: [Event(19.0, "A man opens a door", importance=2)]}
    results, _ = run(make_steps(evs, describe=False), [egap(20, 26, shot)], ing, tmp_path, monkeypatch,
                     span=(0.0, 30.0))
    assert results == []


def test_long_gap_chained_segments(v4, tmp_path, monkeypatch):
    shots = [Shot(0.0, 30.0), Shot(30.0, 100.0)]
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, shots)
    evs = {0.0: [Event(26.0, "A man opens a door.", importance=2)],
           30.0: [Event(35.0, "He sits down.", importance=2)]}
    results, _ = run(make_steps(evs), [egap(25, 45, shots[0])], ing, tmp_path, monkeypatch, span=(0.0, 60.0))
    assert [(g.start, g.end) for g, *_ in results] == [(25, 30), (30.3, 45)]
    assert results[1][0].shot == shots[1]


# --- Micropausa y frases que solo dicen que alguien habla ------------------------------------------

from types import SimpleNamespace  # noqa: E402


def _draft(start: float, dur: float, audio_s: float, importance: int = 2) -> "orch._Draft":
    gap = Gap(start, start + dur, Shot(0.0, 200.0), None, 0)
    dec = Decision(describe=True, importance=importance, review=False, confidence=0.9, tipo="accio", mode="duck")
    return orch._Draft(gap, VisionResult(description="x"), dec, "Surt corrents.",
                       SimpleNamespace(duration=audio_s, audio=b"", text="Surt corrents."), fits=False)


def test_micro_pause_saves_short_draft_that_does_not_fit(v4):
    res = asyncio.run(orch._assign_modes([_draft(16.0, 1.1, 2.1)], None, None, {}, None))
    assert [r[3].mode for r in res] == ["pause"]


def test_micro_pause_limits(v4):
    assert not orch.micro_pause_allowed(_draft(16.0, 1.1, 2.1, importance=1), None)
    assert not orch.micro_pause_allowed(_draft(16.0, 1.1, 6.0), None)
    assert not orch.micro_pause_allowed(_draft(16.0, 1.1, 2.1), 10.0)
    assert orch.micro_pause_allowed(_draft(30.0, 1.1, 2.1), 10.0)


def test_micro_pause_off_without_v4():
    assert not orch.micro_pause_allowed(_draft(16.0, 1.1, 2.1), None)


def test_only_talking():
    assert write_mod.only_talking("Josep Lopes parla.")
    assert write_mod.only_talking("En Lopes parla amb la Mercedes.")
    assert not write_mod.only_talking("En Lopes parla davant del micròfon i agita les mans.")
    assert not write_mod.only_talking("Lopes surt corrents.")


def test_v4_opening_keeps_whole_sentence_and_skips_channel_logo(v4):
    long = "A l'estudi de ràdio, en Lopes parla al micròfon mentre diversos manifestants sostenen pancartes rere el vidre."
    vis = VisionResult(description="x", on_screen_text="3cat", opening_ca=long)
    out = write_mod._v4_opening(vis, 20)
    assert out.endswith("rere el vidre.") and "3cat" not in out
    vis = VisionResult(description="x", on_screen_text="Nadala Batiste", opening_ca="Al menjador, una anciana seu al sofà.")
    assert write_mod._v4_opening(vis, 20).endswith("Nadala Batiste.")
