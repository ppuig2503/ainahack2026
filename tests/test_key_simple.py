"""Camino simple de los momentos clave: frase catalana de la historia, traducción literal de reserva, sin uniones."""

import json
from unittest import mock

from backend.app import config
from backend.app.pipeline import story as st
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.events import Event
from backend.app.pipeline.opening import with_setting
from backend.app.pipeline.scheduler_ad import Slot, schedule
from backend.app.pipeline.vision import VisionResult
from tests.test_events import WINDOW, make_steps, run, gap


def key(t, text_ca="", desc="He lights candles."):
    return Event(t, desc, importance=3, key=True, text_ca=text_ca)


class Fake:
    def __init__(self, *events):
        self.events = list(events)
        setting = None

    setting = None

    def key_events(self, span):
        return self.events


def test_text_ca_survives_parse_consensus_and_events():
    raw = json.dumps({"summary": "s", "cast": [], "setting": {"place": "", "time_of_day": "", "people_count": 0,
                      "people": [], "story_elements_at_start": [], "opening_ca": "Una cuina amb dos persones."},
                      "key_moments": [{"t": 10, "description": "d", "text_ca": " Encén 3 espelmes ", "why_it_matters": "", "kind": "result"}]})
    a, b = st.parse_story(raw, (0.0, 60.0)), st.parse_story(raw.replace("Encén 3", "Altra"), (0.0, 60.0))
    merged = st.consensus([a, b])
    assert merged.moments[0].text_ca == "Encén 3 espelmes" and merged.setting.opening_ca.startswith("Una cuina")
    assert st.StoryBlock.from_dict(merged.to_dict()) == merged
    assert st.Story((merged,)).key_events((0.0, 60.0))[0].text_ca == "Encén 3 espelmes"


def test_key_speaks_text_ca_mechanically_without_write_or_labels(tmp_path):
    spoken, said = [], []
    steps = make_steps({}, spoken)
    steps.factcheck = lambda vis, text, known: True
    steps.translate = lambda d, n: said.append(d) or "no"
    steps.speak = lambda text, sec: (said.append(text), make_steps({}).speak(text, sec))[1]
    run(steps, [gap(8, 14)], tmp=tmp_path, span=WINDOW, story=Fake(key(3.0, "La dona amb jersei vermell encén 3 espelmes.")))
    assert spoken == [] and said[0].startswith("La dona amb jersei vermell encén ")
    assert "3" not in said[0]  # números en paraules


def test_missing_or_unfaithful_text_ca_is_translated_literally(tmp_path):
    for text_ca, check in (("", True), ("Frase inventada.", False)):
        calls, said = [], []
        steps = make_steps({}, [])
        steps.factcheck = lambda vis, text, known, ok=check: ok
        steps.translate = lambda d, n: calls.append((d, n)) or "Encén les espelmes."
        orig = steps.speak
        steps.speak = lambda text, sec: (said.append(text), orig(text, sec))[1]
        run(steps, [gap(8, 14)], tmp=tmp_path, span=WINDOW, story=Fake(key(3.0, text_ca)))
        assert calls and calls[0][0] == "He lights candles." and said == ["Encén les espelmes."]


def test_translate_literal_asks_for_no_additions():
    with mock.patch.object(write_mod.aina, "chat", return_value="Encén espelmes") as chat:
        assert write_mod.translate_literal("He lights candles.", 15) == "Encén espelmes."
    assert "no afegeixis res" in chat.call_args[0][0][1]["content"]


def test_colliding_key_pauses_are_kept_separate_or_the_higher_ranked_wins():
    a, b = key(41.0), key(51.5, desc="b")
    ok = schedule([a, b], [], [(0, 41.0), (41.0, 51.5)])
    assert len(ok.assignments) == 2 or all(len(x.events) == 1 for x in ok.assignments)
    higher = schedule([a, Event(51.5, "b", importance=3, key=True)], [], [])
    assert all(len(x.events) == 1 for x in higher.assignments) and len(higher.assignments) == 1


def test_window_events_are_not_combined_in_simple_mode():
    plan = schedule([Event(1.0, "a", importance=3), Event(2.0, "b", importance=3)], [Slot(2.0, 10.0)], [])
    assert len(plan.assignments[0].events) == 1


def test_opening_ca_is_used_with_mechanical_cleanup_and_fallback_is_the_draft():
    setting = st.Setting("Una cuina", "de dia", ("la dona rossa",), ("una taula",), 1, "«Una cuina amb 2 persones»")
    vis = with_setting(VisionResult(description="x"), st.Story((st.StoryBlock(0.0, 60.0, "s", setting),)))
    dec = Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=3, tipo="escena", opening=True)
    assert write_mod.write(vis, dec, 20) == "Una cuina amb dos persones."
    bare = with_setting(VisionResult(description="x"), st.Story((st.StoryBlock(0.0, 60.0, "s", st.Setting("Una cuina", "", (), ("una taula",), 0)),)))
    assert bare.opening_ca == "" and bare.opening_draft
    with mock.patch.object(write_mod, "_polish_opening", side_effect=lambda draft, *a: draft):
        assert write_mod.write(bare, dec, 20) == bare.opening_draft


def test_key_path_switch(monkeypatch):
    assert config.KEY_PATH == "simple" and write_mod.apply_cast_labels("Un home entra.", ["l'home alt"]) == "Un home entra."
    monkeypatch.setattr(config, "KEY_PATH", "full")
    assert write_mod.apply_cast_labels("Un home entra.", ["l'home alt"]) == "L'home alt entra."
