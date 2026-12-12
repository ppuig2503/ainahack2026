"""Noms de personatges des del diàleg (sense xarxa)."""

import asyncio
from pathlib import Path

from backend.app.pipeline import names as nm
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.dialogue import DialogueLine
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.memory import VideoMemory, record_evidence
from backend.app.pipeline.vision import VisionResult

LABEL = "el noi de la jaqueta blava"


def test_binding_needs_two_consistent_observations():
    mem = VideoMemory()
    record_evidence(mem, LABEL, "Bruno")
    assert mem.names == {}
    record_evidence(mem, LABEL, "Bruno")
    assert mem.names == {LABEL: "Bruno"}


def test_conflict_blocks_and_deactivates():
    mem = VideoMemory()
    for _ in range(2):
        record_evidence(mem, LABEL, "Bruno")
    record_evidence(mem, LABEL, "Pau")  # la misma etiqueta con otro nombre
    assert mem.names == {}
    mem2 = VideoMemory()
    for _ in range(2):
        record_evidence(mem2, "la dona del jersei vermell", "Berta")
    record_evidence(mem2, LABEL, "Berta")  # el mismo nombre en otra etiqueta
    assert mem2.names == {}


def test_article_rules():
    assert nm.personal_article("Bruno", "el noi de la jaqueta") == "en Bruno"
    assert nm.personal_article("Berta", "la noia de blau") == "la Berta"
    assert nm.personal_article("Anna", "la dona gran") == "l'Anna"
    assert nm.personal_article("Arnau", "l'home alt") == "n'Arnau"
    assert nm.personal_article("Max", "el gos") is None


def test_first_use_keeps_appearance_then_bare():
    names = {LABEL: "Bruno"}
    first = nm.apply_names(f"Ara {LABEL} obre la porta.", names, ["Bruno"])
    assert first == f"Ara en Bruno, {LABEL} obre la porta."
    assert nm.apply_names(f"El noi de la jaqueta blava surt.", names, []) == "En Bruno surt."
    assert nm.apply_names("Un home surt.", names, ["Bruno"]) == "Un home surt."  # sin etiqueta: nada


def test_memory_roundtrip_keeps_names():
    mem = VideoMemory()
    for _ in range(2):
        record_evidence(mem, LABEL, "Bruno")
    assert VideoMemory.from_json(mem.to_json()).names == {LABEL: "Bruno"}


SHOT = Shot(0.0, 100.0)


def _run_names(tmp, bind, mention_kind="addressed", mem=None, span=(0.0, 100.0), extra=None):
    extra = [] if extra is None else extra
    lines_text = {12.0: "Bruno, això també va per tu.", 40.0: "Vine aquí, Bruno.", 80.0: "Sóc la Berta."}

    def vision(video, gap, context, frames_dir):
        return VisionResult(description="A boy", people=["boy in blue jacket"])

    def decide(gap, vis, context="", prev=None):
        return Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=2, tipo="accio")

    steps = orch.Steps(vision, decide, lambda v, d, b: nm.apply_names(f"{LABEL.capitalize()} camina.", d.names, d.new_names),
                       lambda t, m: stubs.AudioResult(stubs.silent_wav(0.1), 0.1, 1.0, t),
                       merge_cast=lambda cast, new: [LABEL],
                       transcribe_region=lambda a, s, e: lines_text[s],
                       extract_names=lambda texts: (extra.append(list(texts)) or [nm.NameMention(k, "Bruno", mention_kind) for k, t in enumerate(texts) if "Bruno" in t]),
                       bind_name=bind)
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [SHOT])
    gaps = [Gap(20.0, 26.0, SHOT, None, 0, look_from=10.0), Gap(45.0, 50.0, SHOT, None, 0, look_from=36.0)]
    mem = mem or VideoMemory()
    res, _ = asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp, memory=mem,
                                           speech=[(12.0, 14.0), (40.0, 42.0), (80.0, 82.0)], span=span))
    return res, mem


def test_name_activates_after_two_observations_and_is_used(tmp_path):
    res, mem = _run_names(tmp_path, lambda *a: (LABEL, 0.9))
    assert mem.names == {LABEL: "Bruno"}
    assert res[0][1] == f"{LABEL.capitalize()} camina."  # aún no activo: sin nombre
    assert res[1][1] == f"En Bruno, {LABEL} camina."  # activo, primer uso con aspecto


def test_low_confidence_or_none_never_binds(tmp_path):
    for answer in ((LABEL, 0.3), (None, 0.9)):
        res, mem = _run_names(tmp_path / str(answer), lambda *a, ans=answer: ans)
        assert mem.names == {} and "Bruno" not in res[1][1]


def test_other_mentions_are_not_bound(tmp_path):
    calls = []
    _, mem = _run_names(tmp_path, lambda *a: calls.append(1) or (LABEL, 0.9), mention_kind="other")
    assert calls == [] and mem.names == {}


def test_span_transcribes_all_regions_in_one_names_call(tmp_path):
    extra = []
    _run_names(tmp_path, lambda *a: (LABEL, 0.9), extra=extra)
    assert extra == [["Bruno, això també va per tu.", "Vine aquí, Bruno.", "Sóc la Berta."]]  # vocativo inicial incluido


def test_without_span_only_window_lines(tmp_path):
    extra = []
    _, mem = _run_names(tmp_path, lambda *a: (LABEL, 0.9), span=None, extra=extra)
    assert extra == [] and mem.names == {}


def test_stops_after_max_attempts_and_binds_in_parallel():
    calls = []
    steps = orch.Steps(None, None, None, None, bind_name=lambda *a: calls.append(a[2]) or (None, 0.9))
    mem = VideoMemory(cast=[LABEL])
    gap = Gap(90.0, 95.0, SHOT, None, 0)
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [SHOT])
    sem = asyncio.Semaphore(4)
    ments = [(DialogueLine(float(k), k + 0.5, "x"), nm.NameMention(0, "Bruno", "addressed")) for k in range(5)]
    asyncio.run(orch._update_names(steps, mem, ing, gap, ments[:4], Path("/tmp"), {}, sem))
    assert len(calls) == 4 and mem.name_misses == {"Bruno": 4}
    asyncio.run(orch._update_names(steps, mem, ing, gap, ments[4:], Path("/tmp"), {}, sem))
    assert len(calls) == 4  # ya no se intenta


def test_names_disabled_by_default(monkeypatch):
    from backend.app import config
    assert config.NAMES_ENABLED is False
    monkeypatch.setattr(orch.settings.__class__, "has_aina_key", property(lambda s: True))
    monkeypatch.setattr(orch.settings.__class__, "has_gemini_key", property(lambda s: True))
    steps = orch.default_steps()
    assert steps.extract_names is None and steps.bind_name is None
    monkeypatch.setattr(orch, "NAMES_ENABLED", True)
    steps = orch.default_steps()
    assert steps.extract_names is not None and steps.bind_name is not None
