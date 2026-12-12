"""Personajes: entradas, etiquetas fijas, nombres de la historia y sujetos genéricos."""

import json
from types import SimpleNamespace

from backend.app.pipeline import events as events_mod
from backend.app.pipeline import names as nm
from backend.app.pipeline import story as story_mod
from backend.app.pipeline import vision as vision_mod
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.card import ACTIVE, Card
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.event_engine import downgrade_introduced
from backend.app.pipeline.events import Event
from backend.app.pipeline.memory import VideoMemory, mark_introduced, people_hint
from backend.app.pipeline.orchestrator import adopt_story_cast
from backend.app.pipeline.scheduler_ad import Slot, schedule

WINDOW = (0.0, 30.0)


def raw_event(kind, importance, t=5, people=("woman in red coat",)):
    return {"t": t, "description": "A woman walks in.", "on_screen_text": "", "importance": importance,
            "place": "room", "people": list(people), "kind": kind}


def parse(*items):
    return events_mod.parse_events(json.dumps({"events": list(items)}), WINDOW)


def dec(**kw):
    base = dict(describe=True, review=False, mode="duck", confidence=0.9, importance=2, tipo="accio")
    return Decision(**{**base, **kw})


# --- A. entradas -------------------------------------------------------------------------------

def test_entrance_is_a_kind_in_schema_and_rule():
    assert "entrance" in events_mod.EVENT_KINDS
    enum = events_mod.with_kind(events_mod.EVENT_SCHEMA)["properties"]["events"]["items"]["properties"]["kind"]
    assert "entrance" in enum["enum"] and "NOT seen before" in events_mod.KIND_RULE


def test_entrance_importance_is_clamped_to_two_and_keeps_original():
    e, = parse(raw_event("entrance", 0))
    assert e.kind == "entrance" and e.importance == 2 and e.gemini_importance == 0
    e3, = parse(raw_event("entrance", 3))
    assert e3.importance == 3 and e3.gemini_importance == -1
    other, = parse(raw_event("action", 0))
    assert other.importance == 0
    assert Event.from_dict(e.to_dict()) == e


def test_entrance_beats_action_of_equal_importance(v4):
    action = Event(4.0, "A man pours coffee.", importance=2, kind="action")
    entrance = Event(3.0, "A woman walks in.", importance=2, kind="entrance", people=("x",))
    plan = schedule([action, entrance], [Slot(6, 9)])
    assert [e.description for e in plan.assignments[0].events] == ["A woman walks in."]


def test_entrance_fits_low_slot_like_an_action(v4):
    from backend.app.pipeline.scheduler_ad import _low_ok
    e = Event(1.0, "x", importance=1, kind="entrance")
    assert _low_ok(e, Slot(2, 2 + 1.9)) == _low_ok(Event(1.0, "x", importance=1, kind="action"), Slot(2, 3.9))


def test_introduced_entrance_is_downgraded_to_action():
    mem = VideoMemory(introduced_people=["la dona de l'abric vermell"], introduced=["Laura"])
    old = Event(3.0, "Woman returns.", importance=2, kind="entrance", gemini_importance=1,
                people=("La  dona de l'abric VERMELL",))
    new = Event(8.0, "A boy walks in.", importance=2, kind="entrance", people=("boy in blue",))
    named = Event(9.0, "Laura enters.", importance=3, kind="entrance", people=("Laura",))
    out = downgrade_introduced([old, new, named], mem)
    assert [(e.kind, e.importance) for e in out] == [("action", 1), ("entrance", 2), ("action", 3)]
    again = Event(12.0, "Boy enters again.", importance=2, kind="entrance", gemini_importance=2,
                  people=("boy in blue",))
    assert downgrade_introduced([new, again], mem)[1].kind == "action"  # presentado antes en la misma lista


# --- B. people hint ----------------------------------------------------------------------------

def test_people_hint():
    assert people_hint(VideoMemory()) == ""
    mem = VideoMemory(cast=["l'home alt", "la dona gran"], names={"la dona gran": "Berta"},
                      introduced_people=["l'home alt"])
    hint = people_hint(mem)
    assert 'put their EXACT label in "people"' in hint
    assert "- «l'home alt»\n" in hint and "- «la dona gran» = Berta" in hint
    assert hint.endswith("Already introduced to the listener: l'home alt")


def test_base_rules_include_people_hint_and_distinctive_rule():
    plain = vision_mod.base_rules()
    assert "DISTINCTIVE" in plain[4] and not any("People in this video" in r for r in plain)
    token = ACTIVE.set(Card(people="People in this video: x"))
    try:
        assert vision_mod.base_rules()[-1] == "People in this video: x"
        with_sheet = vision_mod.base_rules("Known characters: Goku")
        assert with_sheet[4] == vision_mod.NAME_RULE and "never just" in vision_mod.NAME_RULE
    finally:
        ACTIVE.reset(token)


# --- C. nombres de la historia -----------------------------------------------------------------

def story_json(cast, names):
    return json.dumps({"summary": "S.", "cast": cast, "names": names,
                       "setting": {"place": "", "time_of_day": "", "people_count": 0, "people": [],
                                   "story_elements_at_start": [], "opening_ca": ""},
                       "key_moments": []})


def n(label, name, gender="m"):
    return {"label": label, "name": name, "gender": gender}


def test_story_schema_and_prompt_ask_for_names():
    assert "names" in story_mod.STORY_SCHEMA["required"]
    item = story_mod.STORY_SCHEMA["properties"]["names"]["items"]
    assert item["properties"]["gender"]["enum"] == ["m", "f", "unknown"]
    prompt = story_mod.build_story_prompt(WINDOW)
    assert '"names"' in prompt and "CERTAIN" in prompt and "«un home»" in prompt


def test_parse_story_names_clean_and_conflicts():
    cast = ["l'home alt", "la dona gran", "el nen"]
    block = story_mod.parse_story(story_json(cast, [
        n("L'HOME  alt", "Marc"), n("la dona gran", "Berta", "f"), n("el pare", "Pau"),  # fuera del reparto
        n("el nen", " "), n("el nen", "Joan", "x"),
    ]), WINDOW)
    assert block.names == (("l'home alt", "Marc", "m"), ("la dona gran", "Berta", "f"), ("el nen", "Joan", "unknown"))
    clash = story_mod.parse_story(story_json(cast, [n(cast[0], "Marc"), n(cast[1], "marc"), n(cast[2], "Joan"),
                                                    n(cast[2], "Pau")]), WINDOW)
    assert clash.names == ()  # un nombre con dos etiquetas y una etiqueta con dos nombres: se caen todos
    dup = story_mod.parse_story(story_json(cast, [n(cast[0], "Marc"), n(cast[0], "marc")]), WINDOW)
    assert len(dup.names) == 1
    assert story_mod.StoryBlock.from_dict(block.to_dict()) == block
    old = block.to_dict()
    del old["names"]
    assert story_mod.StoryBlock.from_dict(old).names == ()


def test_consensus_keeps_name_only_if_all_runs_agree():
    cast = ["l'home alt", "la dona gran"]
    a = story_mod.parse_story(story_json(cast, [n(cast[0], "Marc"), n(cast[1], "Berta", "f")]), WINDOW)
    b = story_mod.parse_story(story_json(cast, [n(cast[0], "marc"), n(cast[1], "Anna", "f")]), WINDOW)
    assert story_mod.consensus([a, b]).names == (("l'home alt", "Marc", "m"),)
    assert story_mod.consensus([a]).names == a.names


def test_story_names_merge_across_blocks():
    b1 = story_mod.StoryBlock(0, 30, "s", cast=("a",), names=(("a", "Marc", "m"), ("b", "Pau", "m")))
    b2 = story_mod.StoryBlock(30, 60, "s", cast=("a",), names=(("a", "Marc", "m"), ("c", "Pau", "m")))
    # entre bloques la etiqueta de una persona puede cambiar: «Pau» se queda con las dos
    assert story_mod.Story((b1, b2)).names == [("a", "Marc", "m"), ("b", "Pau", "m"), ("c", "Pau", "m")]


def test_story_versions_bumped():
    assert story_mod.STORY_VERSION == 6 and story_mod.STORY_VERSION_V4 == 7


def test_adopt_story_cast_loads_names_and_genders():
    cast = ["l'home alt", "la dona gran"]
    block = story_mod.StoryBlock(0, 30, "s", cast=tuple(cast),
                                 names=(("L'home alt", "Marc", "m"), ("la dona gran", "Berta", "f"),
                                        ("el desconegut", "Pau", "m")))
    mem = VideoMemory()
    adopt_story_cast(mem, story_mod.Story((block,)))
    assert mem.cast == cast and mem.cast_fixed
    assert mem.names == {"l'home alt": "Marc", "la dona gran": "Berta"}
    assert mem.name_genders == {"Marc": "m", "Berta": "f"}
    adopt_story_cast(VideoMemory(), SimpleNamespace(cast=[], names=[]))  # sin historia: sin error


# --- D. nombres, genéricos y sustitución -------------------------------------------------------

def test_apply_names_with_genders_and_fallbacks():
    label = "el guerrer del quimono taronja"
    assert nm.apply_names(f"{label.capitalize()} salta.", {label: "Goku"}, [], {"Goku": "m"}) == "En Goku salta."
    assert nm.apply_names(f"Veiem {label}.", {label: "Goku"}, ["Goku"], {"Goku": "m"}) == f"Veiem en Goku, {label}."
    assert nm.apply_names(f"Veiem {label}.", {label: "Anna"}, [], {"Anna": "f"}) == "Veiem l'Anna."
    assert nm.apply_names(f"Veiem {label}.", {label: "Goku"}, []) == "Veiem Goku."  # sin género: nombre pelado
    assert nm.personal_article("Max", "el gos") is None
    assert nm.personal_article("Bruno", "el noi de la jaqueta", {"Bruno": "f"}) == "la Bruno"  # el género manda


def test_generic_people_detection():
    assert write_mod.generic_people("Un home abraça un home de pell verda.") == ["Un home"]
    assert write_mod.generic_people("Una dona entra. Algú crida. Un altre home seu.") == [
        "Una dona", "Algú", "Un altre home"]
    assert write_mod.generic_people("L'home obre la porta i la dona surt.") == ["L'home", "la dona"]
    assert write_mod.generic_people("Una persona mira.") == ["Una persona"]
    for ok in ("Un home amb barret entra.", "Una dona de l'abric vermell seu.", "L'home alt surt.",
               "Un home vestit de blau riu.", "La dona que parla es gira.", "En Goku salta.",
               "Un home d'uns trenta anys seu."):
        assert write_mod.generic_people(ok) == [], ok
    assert write_mod.generic_people("L'home xaró entra.", ["l'home xaró"]) == []  # etiqueta conocida


def test_generic_replaced_by_the_single_label_in_scene():
    d = dec(cast=["l'home de la camisa ratllada", "la dona gran"])
    out = write_mod.substitute_generic("Un home obre la porta.", d, ["l'home de la camisa ratllada"])
    assert out == "L'home de la camisa ratllada obre la porta."
    out = write_mod.substitute_generic("A la cuina, un home seu.", d, ["L'home de la camisa ratllada"])
    assert out == "A la cuina, l'home de la camisa ratllada seu."
    # dos etiquetas, ninguna, o de otro género: se deja tal cual
    assert write_mod.substitute_generic("Un home seu.", d, list(d.cast)) == "Un home seu."
    assert write_mod.substitute_generic("Un home seu.", d, []) == "Un home seu."
    assert write_mod.substitute_generic("Un home seu.", d, ["la dona gran"]) == "Un home seu."
    assert write_mod.substitute_generic("Una persona seu.", d, ["la dona gran"]) == "La dona gran seu."


def test_personalize_applies_names_then_generic_fix():
    d = dec(cast=["el guerrer del quimono taronja"], names={"el guerrer del quimono taronja": "Goku"},
            name_genders={"Goku": "m"})
    out = write_mod.personalize("El guerrer del quimono taronja salta.", d, [], force=True)
    assert out == "En Goku salta."


def test_alia_prompts_no_longer_recommend_bare_generic():
    assert "descripcions neutres" not in write_mod.SYSTEM_PROMPT
    assert "distintiva" in write_mod.SYSTEM_PROMPT and "distintiva" in write_mod.CAST_RULE


# --- memoria -----------------------------------------------------------------------------------

def test_mark_introduced():
    mem = VideoMemory(cast=["l'home alt", "la dona gran", "el nen"],
                      names={"la dona gran": "Berta", "el nen": "Pau"})
    mark_introduced(mem, [])
    assert mem.introduced_people == []
    mark_introduced(mem, ["L'home  alt entra.", "Veiem la Berta."])
    assert mem.introduced_people == ["l'home alt", "la dona gran", "Berta"]
    mark_introduced(mem, ["L'home alt marxa."])
    assert len(mem.introduced_people) == 3  # sin repetidos


def test_memory_roundtrip_and_old_json():
    mem = VideoMemory(cast=["a"], introduced_people=["a"], name_genders={"Marc": "m"})
    assert VideoMemory.from_json(mem.to_json()) == mem
    old = mem.to_json()
    del old["introduced_people"], old["name_genders"]
    loaded = VideoMemory.from_json(old)
    assert loaded.introduced_people == [] and loaded.name_genders == {}


def test_record_evidence_keeps_story_names():
    from backend.app.pipeline.memory import record_evidence
    mem = VideoMemory(cast=["a", "b"], names={"a": "Marc"})
    for _ in range(5):
        record_evidence(mem, "b", "Pau")
    assert mem.names.get("a") == "Marc" and mem.names.get("b") == "Pau"


def test_speak_key_personalises_story_sentence(monkeypatch):
    import asyncio

    from backend.app import config
    from backend.app.pipeline import event_engine as eng
    from backend.app.pipeline.vision import VisionResult

    monkeypatch.setattr(config, "KEY_PATH", "simple")

    async def fake_key_text(*a, **k):
        return "El guerrer del quimono taronja abraça un home de pell verda."

    async def fake_call(name, fn, *args, **kw):
        return SimpleNamespace(duration=1.0, text="")

    monkeypatch.setattr(eng, "key_text", fake_key_text)
    monkeypatch.setattr(eng, "_call", fake_call)
    label = "el guerrer del quimono taronja"
    d = dec(cast=[label], names={label: "Goku"}, new_names=["Goku"], name_genders={"Goku": "m"})
    monkeypatch.setattr(eng, "budget_words", lambda g, m: 10)
    gap = SimpleNamespace(duration=5.0)
    draft = asyncio.run(eng._speak_key(SimpleNamespace(speak=None), gap, VisionResult(description="x"), d, {}, 0,
                                       Event(1.0, "x", key=True), True))
    assert draft.written == "En Goku, el guerrer del quimono taronja abraça un home de pell verda."


def test_merge_block_names_keeps_same_name_with_new_label():
    from backend.app.pipeline.story import merge_block_names

    out = merge_block_names([[("el noi de samarreta verda", "David", "m")],
                             [("el noi de la jaqueta", "David", "m"), ("l'home alt", "Lopes", "m")],
                             [("l'home alt", "Ramon", "m")]])
    assert ("el noi de samarreta verda", "David", "m") in out
    assert ("el noi de la jaqueta", "David", "m") in out
    assert all(label != "l'home alt" for label, _, _ in out)


def test_speak_keeps_original_if_shortening_loses_the_label(monkeypatch):
    from backend.app.pipeline import tts

    calls = []

    def fake_attempt(text, max_seconds):
        calls.append(text)
        return tts.AudioResult(audio=b"", duration=3.0, speed=1.0, text=text, fits=False)

    monkeypatch.setattr(tts, "_attempt", fake_attempt)
    monkeypatch.setattr(tts.write, "shorten", lambda text, budget: "L'home somriu.")
    out = tts.speak("L'home de la camisa beix somriu.", 1.0)
    assert out.text == "L'home de la camisa beix somriu." and calls == ["L'home de la camisa beix somriu."]


def test_add_missing_article_and_label_to_name():
    from backend.app.pipeline.decide import Decision
    from backend.app.pipeline.write import add_missing_article, personalize

    assert add_missing_article("Home jove amb samarreta verda es toca el canell.") == \
        "L'home jove amb samarreta verda es toca el canell."
    assert add_missing_article("Guerrer lluita contra monstre.") == "El guerrer lluita contra monstre."
    assert add_missing_article("En Goku somriu.") == "En Goku somriu."
    dec = Decision(describe=True, review=False, mode="duck", confidence=1, importance=2, tipo="accio",
                   cast=["l'home jove amb samarreta verda"], names={"l'home jove amb samarreta verda": "David"},
                   name_genders={"David": "m"})
    assert personalize("Home jove amb samarreta verda es toca el canell.", dec) == "En David es toca el canell."


def test_fix_names_full_original_name():
    from backend.app.pipeline import context as ctx

    sheet = ctx.VideoSheet(characters=[ctx.Character(name="Josep Lopes", name_ca="Lopes", confidence=0.95,
                                                     gender="m", short_ca="Lopes")])
    assert ctx.fix_names("En Josep Lopes entra a la cuina.", sheet) == "En Lopes entra a la cuina."


def test_partial_label_ending_in_preposition_is_not_completed():
    from backend.app.pipeline.write import apply_cast_labels

    cast = ["l'home alt amb armilla verda", "l'home baix amb camisa grisa"]
    assert apply_cast_labels("L'home alt amb camisa granat assenyala.", cast, True) == \
        "Un home alt amb camisa granat assenyala."  # otra descripción: no se completa la etiqueta
    assert apply_cast_labels("L'home alt assenyala.", cast, True) == "L'home alt amb armilla verda assenyala."


def test_repeats_detects_same_scene_said_again():
    from backend.app.pipeline.memory import VideoMemory, remember_said, repeats

    a = "Al bar, en Ramon i l'home de blau xerren amb en Josep Lopes darrere la barra."
    assert repeats("En Ramon i l'home de blau amb corbata parlen al bar.", [a]) == a
    assert repeats("En David entra al bar amb un vestit rosa.", [a]) is None
    m = VideoMemory()
    remember_said(m, a)
    remember_said(m, "La cuina és fosca.", new_scene=True)
    assert m.said == ["La cuina és fosca."]
    assert VideoMemory.from_json(m.to_json()).said == m.said

# --- DECIDE_MODE (experimento: solo Gemini / solo CatDecide) ---------------------------------

def test_decide_mode_cat_threshold(monkeypatch):
    from backend.app import config
    from backend.app.pipeline import decide as d
    from backend.app.pipeline.gaps import Gap

    gap = Gap(10.0, 12.0, None, None, 0)
    ans = {"aporta": {"choice": "true", "confidence": 0.7, "decided": False},
           "importancia": {"choice": "1", "confidence": 0.9, "decided": True},
           "tipo": {"choice": "accio", "confidence": 0.9, "decided": True},
           "pausa": {"choice": "false", "confidence": 0.9, "decided": True}}
    monkeypatch.setattr(config, "DECIDE_MODE", "both")
    assert not d.apply_rules(ans, gap, None).describe
    monkeypatch.setattr(config, "DECIDE_MODE", "cat")
    monkeypatch.setattr(config, "CAT_MIN_CONFIDENCE", 0.65)
    assert d.apply_rules(ans, gap, None).describe
    ans["aporta"]["confidence"] = 0.6
    assert not d.apply_rules(ans, gap, None).describe


def test_decide_mode_cat_scheduler_ignores_importance(monkeypatch):
    from backend.app import config
    from backend.app.pipeline.events import Event
    from backend.app.pipeline.scheduler_ad import Slot, _eligible

    e = Event(5.0, "x", importance=0)
    monkeypatch.setattr(config, "DECIDE_MODE", "both")
    assert not _eligible(e, Slot(5.0, 6.0), float("-inf"))
    monkeypatch.setattr(config, "DECIDE_MODE", "cat")
    assert _eligible(e, Slot(5.0, 6.0), float("-inf"))


def test_gemini_decision():
    from backend.app.pipeline.event_engine import gemini_decision
    from backend.app.pipeline.events import Event
    from backend.app.pipeline.scheduler_ad import Assignment, Slot

    dec = gemini_decision(Assignment(Slot(1.0, 3.0), (Event(1.0, "a", importance=1), Event(2.0, "b", importance=2))))
    assert dec.describe and dec.importance == 2 and dec.mode == "duck"
