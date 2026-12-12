"""Pasada de historia: JSON, bloques, prioridad de momentos clave, pausa forzada, apertura, prompts y puntuador."""

import ast
import asyncio
import importlib.util
import json
import re
from pathlib import Path

import pytest

from backend.app import config
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import story as st
from backend.app.pipeline.events import Event
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.opening import build_opening_draft, with_setting
from backend.app.pipeline.scheduler_ad import Slot, schedule
from backend.app.pipeline.vision import VisionResult
from tests.test_events import ING, WINDOW, gap, make_steps, run

ROOT = Path(__file__).resolve().parents[1]
BLOCK = (0.0, 60.0)


def raw(**over):
    data = {"summary": "Dos persones sopen.", "setting": {"place": "dining room", "time_of_day": "evening", "people_count": 2,
            "people": ["man in suit", " "], "story_elements_at_start": ["a set table"]},
            "key_moments": [{"t": 40, "description": "He lights candles", "why_it_matters": "x"},
                            {"t": 10, "description": "Both come out dressed up", "why_it_matters": "y"},
                            {"t": 99, "description": "outside", "why_it_matters": ""},
                            {"t": 5, "description": " ", "why_it_matters": ""}]}
    return json.dumps({**data, **over})


# --- JSON y bloques -----------------------------------------------------------------------

def test_parse_story_validates_sorts_and_roundtrips():
    b = st.parse_story(raw(), (60.0, 120.0))
    assert b.summary == "Dos persones sopen." and b.setting.people == ("man in suit",)
    assert [(m.t, m.description) for m in b.moments] == [(70.0, "Both come out dressed up"), (100.0, "He lights candles")]
    assert st.StoryBlock.from_dict(b.to_dict()) == b


@pytest.mark.parametrize("bad", ["no json", "[]", json.dumps({"summary": " "})])
def test_parse_story_rejects_bad_json(bad):
    with pytest.raises(ValueError):
        st.parse_story(bad, BLOCK)


def test_parse_story_limits_key_moments():
    many = [{"t": i, "description": f"m{i}", "why_it_matters": ""} for i in range(10)]
    assert len(st.parse_story(raw(key_moments=many), BLOCK).moments) == config.STORY_KEY_MOMENTS_MAX


def test_split_blocks():
    assert st.split_blocks(150) == [(0.0, 150.0)] and st.split_blocks(180) == [(0.0, 180.0)]
    assert st.split_blocks(240) == [(0.0, 120.0), (120.0, 240.0)]
    assert len(st.split_blocks(600)) == 5
    assert st.blocks_needed(600, (130.0, 160.0)) == st.split_blocks(600)[:2]  # incluye los anteriores


def test_prompt_has_question_dialogue_and_previous_summary():
    p = st.build_story_prompt((0.0, 60.0), "[0:03] hola", "Abans: res.")
    assert "SEE (not hear)" in p and "[0:03] hola" in p and "Abans: res." in p and "RESULT" in p


def test_get_story_caches_and_chains_previous_summary(tmp_path):
    calls = []

    def story(video, block, dialogue, prev, out_dir):
        calls.append((block, prev))
        return st.StoryBlock(block[0], block[1], f"resum {block[0]:.0f}", moments=(st.KeyMoment(block[0] + 5, "m"),))

    steps = orch.Steps(None, None, None, None, story=story)
    ing = IngestResult("v", Path("v.mp4"), Path("a.wav"), 240.0, [Shot(0, 240)])

    async def go():
        sem = asyncio.Semaphore(2)
        return await st.get_story(ing, steps, None, (130.0, 160.0), tmp_path, sem), \
            await st.get_story(ing, steps, None, (130.0, 160.0), tmp_path, sem)

    first, second = asyncio.run(go())
    assert calls == [((0.0, 120.0), ""), ((120.0, 240.0), "resum 0")] and first == second  # 2.ª vez: de la caché
    assert [e.t for e in first.key_events((120.0, 240.0))] == [125.0]


def test_failed_story_returns_none(tmp_path):
    def boom(*a):
        raise RuntimeError("x")
    ing = IngestResult("v", Path("v.mp4"), Path("a.wav"), 60.0, [Shot(0, 60)])
    steps = orch.Steps(None, None, None, None, story=boom)
    assert asyncio.run(st.get_story(ing, steps, None, BLOCK, tmp_path, asyncio.Semaphore(1))) is None


# --- planificador -------------------------------------------------------------------------

def key(t, desc="k"):
    return Event(t, desc, importance=3, key=True)


def test_key_moment_beats_window_events_and_is_not_combined_with_them():
    plan = schedule([Event(2, "window", importance=3), key(1, "key")], [Slot(4, 12)])
    assert [e.description for e in plan.assignments[0].events] == ["key"]


def test_key_moment_survives_scene_cut_and_goes_alone():
    evs = [key(1, "a"), Event(5, "new scene", importance=2, scene_start=True), key(3, "b")]
    plan = schedule(evs, [Slot(6, 14), Slot(16, 24)])
    # el más reciente primero; "a" ya caducó para el 2.º hueco y pide pausa en su propio t (sin voz cerca)
    assert [(a.slot.start, a.slot.pause, [e.description for e in a.events]) for a in plan.assignments] == [
        (1, True, ["a"]), (6, False, ["b"]), (16, False, ["new scene"])]


def test_dedupe_against_key_uses_time_window():
    window = [Event(10.0, "dup"), Event(13.5, "far"), Event(7.0, "edge")]
    assert [e.description for e in st.dedupe_against_key(window, [key(10.0)])] == ["far"]


def test_key_pause_allowed_inside_normal_interval_but_not_within_20s():
    speech = [(5.0, 15.0)]
    evs = [key(12.0)]
    assert len(schedule(evs, [], speech, last_pause_end=-20.0).assignments) == 1  # 35 s < 45 s: clave sí
    assert schedule(evs, [], speech, last_pause_end=5.0).assignments == []  # 10 s < 20 s
    normal = [Event(12.0, "n", importance=3)]
    assert schedule(normal, [], speech, last_pause_end=-20.0).assignments == []


def test_key_pause_goes_first_and_blocks_close_normal_pause():
    speech = [(5.0, 15.0), (25.0, 30.0)]
    plan = schedule([Event(12.0, "n", importance=3), key(22.0, "k")], [], speech)
    assert [(a.slot.start, a.events[0].description) for a in plan.assignments] == [(22.0, "k")]  # sin corte de frase en 6 s: justo en t


def test_key_pause_in_process_gaps_within_min_interval(tmp_path):
    class Fake:
        def key_events(self, span):
            return [key(12.0, "Both come out dressed up.")]
        setting = None
    steps = make_steps({}, seconds=3.0)
    res, _ = run(steps, [], tmp=tmp_path, span=WINDOW, speech=[(5.0, 15.0)], last_pause_end=-30.0, story=Fake())
    assert [(g.start, d.mode) for g, _, _, d in res] == [(15.0, "pause")]


def test_key_moment_takes_slot_before_window_event(tmp_path, full_path):
    class Fake:
        def key_events(self, span):
            return [key(3.0, "Both come out dressed up.")]
        setting = None
    spoken = []
    steps = make_steps({0.0: [Event(6.0, "A dog runs.", importance=3), Event(4.0, "Near key.", importance=3)]}, spoken)
    run(steps, [gap(8, 14)], tmp=tmp_path, span=WINDOW, story=Fake())
    assert spoken[0][0] == "Both come out dressed up."  # "Near key." (a 1 s) se descartó por duplicado


# --- apertura -----------------------------------------------------------------------------

SETTING = st.Setting("Un espai ampli", "de dia", ("l'home alt amb jersei blau", "l'home baix amb camisa grisa"),
                     ("una taula parada", "un arbre decorat"), 2)


def test_opening_uses_story_setting():
    story = st.Story((st.StoryBlock(0.0, 60.0, "s", SETTING),))
    vis = with_setting(VisionResult(description="A table."), story)
    assert "Un espai ampli, de dia" in vis.description and "una taula parada" in vis.description
    assert vis.place == "Un espai ampli" and vis.people == list(SETTING.people) and vis.description.endswith("A table.")
    plain = VisionResult(description="A table.")
    assert with_setting(plain, None) is plain
    later = st.Story((st.StoryBlock(60.0, 120.0, "s", st.Setting("x")),))
    assert with_setting(plain, later) is plain  # el bloque no empieza en 0


def test_opening_draft_is_place_people_elements_within_budget():
    d = build_opening_draft(SETTING, 40)
    assert d == ("Un espai ampli, de dia. Dos homes: l'home alt amb jersei blau i l'home baix amb camisa grisa. "
                 "Una taula parada i un arbre decorat.")
    short = build_opening_draft(SETTING, 20)
    assert len(short.split()) <= 20 and short.startswith("Un espai ampli, de dia. Dos homes")
    assert build_opening_draft(SETTING, 8) == "Un espai ampli, de dia. Dos homes."
    assert build_opening_draft(SETTING, 5) == "Un espai ampli, de dia."


def test_opening_draft_counts_words_and_crowds():
    mixed = st.Setting("Una aula", "", ("la dona rossa", "l'home calb"), (), 2)
    assert build_opening_draft(mixed, 20) == "Una aula. Dues persones: la dona rossa i l'home calb."
    crowd = st.Setting("Una aula", "", ("el professor calb",), (), 25)
    assert build_opening_draft(crowd, 20) == "Una aula. Molta gent, entre elles el professor calb."
    assert build_opening_draft(st.Setting("Una plaça"), 20) == "Una plaça."


def test_opening_text_uses_draft_and_falls_back_when_polish_is_not_faithful(monkeypatch):
    from backend.app.pipeline import write as w
    story = st.Story((st.StoryBlock(0.0, 60.0, "s", SETTING),))
    vis = with_setting(VisionResult(description="x"), story)
    dec = orch.opening_decision().model_copy(update={"cast": list(SETTING.people)})
    monkeypatch.setattr(w.aina, "chat", lambda *a, **k: "Una sala. Tres nens.")
    monkeypatch.setattr("backend.app.pipeline.factcheck.is_grounded", lambda *a: False)
    out = w.write(vis, dec, 20)
    assert out == build_opening_draft(SETTING, 20)
    monkeypatch.setattr("backend.app.pipeline.factcheck.is_grounded", lambda *a: True)
    assert w.write(vis, dec, 20) == build_opening_draft(SETTING, 20)  # tira hechos del borrador: se rechaza
    faithful = build_opening_draft(SETTING, 20).replace("Dos homes:", "Hi ha dos homes:")
    monkeypatch.setattr(w.aina, "chat", lambda *a, **k: faithful)
    assert w.write(vis, dec, 20) == faithful
    monkeypatch.setattr(w.aina, "chat", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert w.write(vis, dec, 20) == build_opening_draft(SETTING, 20)


def test_opening_in_process_gaps_receives_setting(tmp_path):
    seen = []
    story = st.Story((st.StoryBlock(0.0, 60.0, "s", st.Setting("harbour", "dawn", ("two sailors",), (), 2)),))
    steps = make_steps({})
    inner = steps.write
    steps.write = lambda vis, dec, budget: (seen.append(vis.description) or inner(vis, dec, budget))
    run(steps, [Gap(0.0, 3.0, Shot(0.0, 100.0), None, 0, opening=True)], tmp=tmp_path, span=WINDOW, story=story)
    assert "harbour, dawn" in seen[0] and "two sailors" in seen[0]


# --- prompts sin ejemplos de los vídeos de prueba ------------------------------------------

FORBIDDEN = re.compile(r"christmas|nadal|\btree\b|candle|espelm|tracksuit|xandall|classroom|\baula\b|socrates|"
                       r"s[oò]crates|pissarra|porcelain|porcellana|chalkboard|institut|arbre|bruno|berta|menjador",
                       re.IGNORECASE)


def _strings(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs]


@pytest.mark.parametrize("path", sorted((ROOT / "backend/app/pipeline").glob("*.py")), ids=lambda p: p.name)
def test_prompt_templates_have_no_test_video_words(path):
    if path.name == "stubs.py":
        return
    bad = [s[:60] for s in _strings(path) if FORBIDDEN.search(s)]
    assert bad == []


def test_pipeline_never_reads_gold():
    for path in (ROOT / "backend/app").rglob("*.py"):
        assert [x for x in _strings(path) if "gold" in x.lower()] == [], path  # ni rutas ni nombres de ficheros


# --- puntuador ----------------------------------------------------------------------------

def load_score():
    spec = importlib.util.spec_from_file_location("score", ROOT / "scripts/score.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scorer_parses_verdicts_and_opening_only():
    sc = load_score()
    assert [sc.parse_verdict(x) for x in ["SÍ", " Sí.", "si, clar", "yes", "NO", "No.", "", "Potser"]] == \
        [True, True, True, True, False, False, False, False]
    manifest = {"segments": [{"start": 0.0, "text": {"ca": "Un dinar."}}, {"start": 20.0, "text": {"ca": "Surten."}}]}
    gold = json.loads((ROOT / "docs/gold/plats_bruts.json").read_text(encoding="utf-8"))
    assert len(gold["items"]) == 3
    asked = []

    def ask(messages):
        asked.append(messages[-1]["content"])
        return "SÍ" if "Surten" in messages[-1]["content"] else "NO"

    verdicts = sc.score(manifest, gold, ask)
    assert verdicts == [("obertura", False), ("canvi_de_roba", True), ("espelmes", True)]
    assert "Surten" not in asked[0] and "Un dinar" in asked[0]  # la apertura solo ve el segmento de t=0


def test_cast_label_is_not_duplicated_when_alia_writes_it_partially(full_path):
    from backend.app.pipeline.write import apply_cast_labels
    label = ["l'home calb amb camisa grisa"]
    assert apply_cast_labels("L'home calb surt.", label) == "L'home calb amb camisa grisa surt."
    assert apply_cast_labels("Un home calb amb camisa grisa surt.", label) == "L'home calb amb camisa grisa surt."


# --- pausas de momentos clave: cortes de frase, presupuesto propio, unión -----------------------

def test_key_pause_at_first_sentence_break_within_search_window():
    speech = [(0.0, 10.0), (10.3, 14.0), (20.0, 30.0)]  # cortes: 10.0 (0,3 s), 14.0 (6 s), 30.0
    plan = schedule([key(8.0)], [], speech)
    assert [(a.slot.start, a.slot.pause) for a in plan.assignments] == [(10.0, True)]
    assert [a.slot.start for a in schedule([key(11.0)], [], speech).assignments] == [14.0]


def test_key_pause_ignores_tiny_silences_and_falls_back_to_t():
    speech = [(0.0, 10.0), (10.1, 40.0)]  # 0,1 s no es corte de frase
    assert [a.slot.start for a in schedule([key(8.0)], [], speech).assignments] == [8.0]
    assert [a.slot.start for a in schedule([key(8.0)], [], None).assignments] == [8.0]


def test_two_colliding_key_pauses_are_combined_into_one(full_path):
    plan = schedule([key(10.0, "a"), key(22.0, "b")], [], [])
    assert len(plan.assignments) == 1 and [e.description for e in plan.assignments[0].events] == ["a", "b"]
    assert plan.assignments[0].slot.start == 22.0
    far = schedule([key(10.0, "a"), key(40.0, "b")], [], [])
    assert [a.slot.start for a in far.assignments] == [10.0, 40.0]


def test_key_events_expire_sooner_for_slots():
    plan = schedule([key(1.0, "a")], [Slot(14.0, 20.0)], [])
    assert [(a.slot.pause, a.slot.start) for a in plan.assignments] == [(True, 1.0)]


# --- resultado antes que inicio ------------------------------------------------------------

def km(t, kind, d="x"):
    return st.KeyMoment(t, d, "", kind)


def test_start_is_merged_into_later_moment_within_window():
    out = st.merge_starts([km(21, "start", "go in"), km(26, "result", "come out dressed up")])
    assert [(m.t, m.description) for m in out] == [(26, "come out dressed up")]


def test_start_far_from_next_moment_is_kept_only_when_there_is_no_result():
    assert [m.t for m in st.merge_starts([km(5, "start"), km(40, "state")])] == [5, 40]
    assert [m.t for m in st.merge_starts([km(5, "start"), km(40, "result")])] == [40]


def test_parse_story_reads_kind_and_defaults_unknown():
    items = [{"t": 10, "description": "a", "why_it_matters": "", "kind": "result"},
             {"t": 30, "description": "b", "why_it_matters": "", "kind": "weird"}]
    b = st.parse_story(raw(key_moments=items), BLOCK)
    assert [m.kind for m in b.moments] == ["result", "state"]
    assert st.StoryBlock.from_dict(b.to_dict()) == b


def test_prompt_asks_for_outcomes_not_starts():
    p = st.build_story_prompt(BLOCK)
    assert "OUTCOMES" in p and "\"kind\"" in p


# --- reparto global de la historia ---------------------------------------------------------

def test_cast_labels_do_not_garble_compound_or_overlapping_labels(full_path):
    from backend.app.pipeline.write import apply_cast_labels as apply
    compound = "la dona de la cua de cavall i l'abric vermell"
    assert apply("La dona de la cua de cavall l'abric vermell parla.", [compound]) == compound.capitalize() + " parla."
    assert apply("La dona amb l'abric vermell camina.", [compound]) == compound.capitalize() + " camina."
    assert apply("La dona de la cua de cavall camina.", ["la dona amb ulleres", compound]) == compound.capitalize() + " camina."
    assert apply("L'home calb camina.", ["l'home calb amb camisa grisa"]) == "L'home calb amb camisa grisa camina."


def test_story_cast_merges_blocks_without_repeats_and_roundtrips():
    a = st.StoryBlock(0.0, 60.0, "s", cast=("la dona rossa", "l'home calb"))
    b = st.StoryBlock(60.0, 120.0, "s", cast=("La dona rossa", "el nen petit"))
    assert st.Story((a, b)).cast == ["la dona rossa", "l'home calb", "el nen petit"]
    assert st.StoryBlock.from_dict(a.to_dict()) == a
    assert st.parse_story(raw(cast=["la dona rossa", " "]), BLOCK).cast == ("la dona rossa",)


def test_story_cast_becomes_video_memory_and_skips_merge_cast():
    from backend.app.pipeline.memory import VideoMemory
    mem = VideoMemory(cast=["old"])
    orch.adopt_story_cast(mem, st.Story((st.StoryBlock(0.0, 60.0, "s", cast=("la dona rossa",)),)))
    assert mem.cast == ["la dona rossa"] and mem.cast_fixed
    assert VideoMemory.from_json(mem.to_json()).cast_fixed
    calls = []
    steps = orch.Steps(None, None, None, None, merge_cast=lambda *a: calls.append(a) or ["x"])
    asyncio.run(orch._update_cast(steps, mem, VisionResult(description="d", people=["new person"]), {}))
    assert not calls and mem.cast == ["la dona rossa"]
    plain = VideoMemory()
    orch.adopt_story_cast(plain, None)
    assert plain.cast == [] and not plain.cast_fixed


# --- menos variación: temperatura 0 y autoconsistencia -------------------------------------

def block_with(*moments):
    return st.StoryBlock(0.0, 60.0, "s", moments=tuple(st.KeyMoment(t, d, "", k) for t, d, k in moments))


def test_consensus_keeps_moments_in_all_runs_and_averages_time():
    a = block_with((10, "a", "state"), (30, "b", "state"), (50, "only a", "state"))
    b = block_with((12, "a2", "result"), (33.5, "b2", "state"), (20, "only b", "state"))
    out = st.consensus([a, b])
    assert [(m.t, m.description, m.kind) for m in out.moments] == [(11.0, "a", "result"), (31.75, "b", "state")]
    assert st.consensus([a]) is a  # una sola llamada válida (la otra falló): sus momentos tal cual


def test_consensus_without_any_match_falls_back_to_first_run():
    a, b = block_with((5, "a", "state")), block_with((40, "b", "state"))
    assert st.consensus([a, b]).moments == a.moments


def test_describe_story_runs_in_parallel_and_survives_one_failure(monkeypatch, tmp_path):
    from backend.app.pipeline import events_video
    monkeypatch.setattr(events_video, "window_clip", lambda *a, **k: _FakeClip())
    calls = []

    def one(clip, block, prompt):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return block_with((10, "a", "state"))
    monkeypatch.setattr(st, "_one_run", one)
    monkeypatch.setattr(st, "STORY_RUNS", 2)
    out = st.describe_story(tmp_path / "v.mp4", BLOCK, "", "", tmp_path)
    assert len(calls) == 2 and [m.t for m in out.moments] == [10]
    monkeypatch.setattr(st, "_one_run", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        st.describe_story(tmp_path / "v.mp4", BLOCK, "", "", tmp_path)
    monkeypatch.setattr(st, "STORY_RUNS", 1)
    calls.clear()
    monkeypatch.setattr(st, "_one_run", lambda *a: calls.append(1) or block_with())
    st.describe_story(tmp_path / "v.mp4", BLOCK, "", "", tmp_path)
    assert len(calls) == 1


class _FakeClip:
    def read_bytes(self):
        return b"clip"


def test_gemini_config_uses_lowest_temperature():
    from types import SimpleNamespace
    from backend.app.clients import gemini
    types = SimpleNamespace(GenerateContentConfig=lambda **kw: kw)
    assert gemini._generation_config(types, None) == {"temperature": 0.0}
    assert gemini._generation_config(types, {"a": 1})["temperature"] == 0.0


def test_single_person_opening_uses_just_the_label():
    one = st.Setting("Una cuina", "", ("la dona rossa",), ("una taula",), 1)
    assert build_opening_draft(one, 20) == "Una cuina. La dona rossa. Una taula."


def test_key_moment_retries_without_cast_labels_when_factcheck_fails():
    from backend.app.pipeline.decide import Decision
    calls = []
    steps = orch.Steps(None, None, lambda *a: "Frase amb etiqueta mal posada.", None,
                       factcheck=lambda vis, text, known: text == "Frase neta.",
                       rewrite=lambda vis, dec, budget, bad: (calls.append(list(dec.cast)) or
                                                              ("Frase neta." if not dec.cast else "Encara bruta.")))
    vis = VisionResult(description="x")
    dec = Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=3, tipo="escena",
                   cast=["l'home alt"], key=True)
    out = asyncio.run(orch._checked_write(steps, vis, dec, 15, {}, "t"))
    assert out == "Frase neta." and calls == [["l'home alt"], []]
    normal = dec.model_copy(update={"key": False})
    assert asyncio.run(orch._checked_write(steps, vis, normal, 15, {}, "t")) == ""


def test_key_moment_skips_short_slot_and_pauses_combined_with_neighbour(full_path):
    plan = schedule([key(41.0, "a"), key(51.5, "b")], [Slot(49.2, 52.0)], [])
    assert len(plan.assignments) == 1 and plan.assignments[0].slot.pause
    assert [e.description for e in plan.assignments[0].events] == ["a", "b"]
    assert schedule([key(10.0, "a")], [Slot(10.0, 15.0)], []).assignments[0].slot.pause is False


# --- streaming: el primer trozo no espera a la historia de todo el vídeo ------------------

def test_progressive_split_uses_block_seconds():
    assert st.split_blocks(180, progressive=True) == [(0.0, 90.0), (90.0, 180.0)]
    assert st.split_blocks(100, progressive=True) == [(0.0, 100.0)]
    assert st.blocks_needed(180, (0.0, 30.0), progressive=True) == [(0.0, 90.0)]


def test_progressive_story_waits_only_for_first_block_and_prefetches_rest(tmp_path):
    calls = []

    def story(video, block, dialogue, prev, out_dir, *extra):
        calls.append(block)
        return st.StoryBlock(block[0], block[1], f"resum {block[0]:.0f}", moments=())

    steps = orch.Steps(None, None, None, None, story=story)
    ing = IngestResult("v", Path("v.mp4"), Path("a.wav"), 180.0, [Shot(0, 180)])

    async def go():
        sem = asyncio.Semaphore(2)
        first = await st.get_story(ing, steps, None, (0.0, 30.0), tmp_path, sem, progressive=True)
        at_return = list(calls)
        await asyncio.gather(*st._prefetch.values())
        return first, at_return

    first, at_return = asyncio.run(go())
    assert at_return == [(0.0, 90.0)] and len(first.blocks) == 1  # el chunk 0 solo esperó al bloque 0
    assert calls == [(0.0, 90.0), (90.0, 180.0)]  # el segundo se calculó después, encadenado
