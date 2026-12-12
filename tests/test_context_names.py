"""fix_names, ficha activa en visión/redacción y nombres ya presentados entre trozos (sin red)."""

import asyncio
from dataclasses import replace

from backend.app import chunks
from backend.app.pipeline import context as ctx
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import story as story_mod
from backend.app.pipeline import vision as vision_mod
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.card import ACTIVE, Card
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.vision import VisionResult
from backend.app.schemas import StreamSegment


def sh(gender="m", **kw):
    chars = [
        ctx.Character(name="Goku", name_ca="Son Goku", short_ca="Goku", gender=gender, confidence=0.9),
        ctx.Character(name="Vegeta", name_ca="Vegeta", gender=gender, confidence=0.9),
        ctx.Character(name="Arale", name_ca="Arale", gender="f", confidence=0.9),
    ]
    return ctx.VideoSheet(characters=chars)


def test_fix_names_article_and_contraction():
    s = sh()
    assert ctx.fix_names("Goku colpeja Vegeta.", s, ["Son Goku", "Vegeta"]) == "En Goku colpeja en Vegeta."
    assert ctx.fix_names("Un cop a la cara de Vegeta.", s, ["Vegeta"]) == "Un cop a la cara d'en Vegeta."
    assert ctx.fix_names("Mira de l'Arale.", s, []) == "Mira de l'Arale."


def test_fix_names_full_then_short():
    s = sh()
    assert ctx.fix_names("Son Goku salta.", s, []) == "En Son Goku salta."
    assert ctx.fix_names("Goku salta.", s, []) == "En Son Goku salta."  # no presentado: forma completa
    assert ctx.fix_names("Son Goku salta.", s, ["Son Goku"]) == "En Goku salta."
    assert ctx.fix_names("Son Goku salta i Goku riu.", s, []) == "En Son Goku salta i en Goku riu."


def test_fix_names_capitals_and_no_duplicate_article():
    s = sh()
    assert ctx.fix_names("En Goku salta.", s, ["Son Goku"]) == "En Goku salta."
    assert ctx.fix_names("Salta. la Goku riu.", s, ["Son Goku"]) == "Salta. En Goku riu."
    assert ctx.fix_names("Veu en Son Goku.", s, []) == "Veu en Son Goku."
    assert ctx.fix_names("Veu l'Vegeta.", s, ["Vegeta"]) == "Veu en Vegeta."


def test_fix_names_gender_unknown_and_feminine():
    s = sh(gender="")
    assert ctx.fix_names("Veu la Vegeta i Goku.", s, ["Vegeta", "Son Goku"]) == "Veu la Vegeta i Goku."
    assert ctx.fix_names("Cop a la cara de en Vegeta.", s, ["Vegeta"]) == "Cop a la cara de en Vegeta."
    assert ctx.fix_names("Veu Arale.", sh(), []) == "Veu l'Arale."
    assert ctx.fix_names("Hola.", None, []) == "Hola."


def test_introduced_recognises_short_name():
    s = ctx.VideoSheet(characters=[ctx.Character(name="X", name_ca="Monkey D. Luffy", short_ca="Rufi",
                                                 confidence=0.9)])
    assert ctx.introduced_names(s, ["En Rufi corre."]) == ["Monkey D. Luffy"]


def test_card_reaches_vision_and_write_prompts(tmp_path):
    dec = Decision(describe=True, review=False, mode="duck", confidence=0.9, importance=2, tipo="accio")
    assert "Known characters" not in vision_mod.build_prompt(False, "")
    plain = write_mod.build_prompt(VisionResult(description="x"), dec, 10)
    assert write_mod.build_prompt(VisionResult(description="x"), dec, 10, ("Goku",)) != plain
    token = ACTIVE.set(Card(hint=ctx.vision_hint(sh()), names=("Son Goku",)))
    try:
        assert "Known characters" in vision_mod.build_prompt(False, "")
        assert "Known characters" in story_mod.build_story_prompt((0.0, 60.0))
    finally:
        ACTIVE.reset(token)
    assert "Known characters" not in vision_mod.build_prompt(False, "")


def _ing(tmp_path):
    shot = Shot(0, 10)
    return [Gap(1.0, 5.0, shot, None, 0)], IngestResult("v", tmp_path / "v.mp4", tmp_path / "a.wav", 10.0, [shot])


def test_process_gaps_fix_names(tmp_path):
    gaps, ing = _ing(tmp_path)
    spoken = []
    base = orch.offline_steps()

    def speak(text, max_seconds):
        spoken.append(text)
        return base.speak(text, max_seconds)

    steps = replace(base, write=lambda v, d, b, names=(): "Goku salta.", speak=speak)
    asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp_path, sheet=sh()))
    assert spoken == ["En Son Goku salta."]
    spoken.clear()
    asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp_path))  # sin ficha: texto intacto
    assert spoken == ["Goku salta."]


def _prep(tmp_path):
    shots = [Shot(0.0, 100.0)]
    gaps = [Gap(10.0, 14.0, shots[0], None, 0)]
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 100.0, shots)
    (tmp_path / "fake.mp4").write_bytes(b"x")
    return chunks.Prepared("fake", tmp_path / "fake.mp4", 100.0, ing, gaps, "", 30.0, sh())


def test_introduced_names_between_chunks(tmp_path, monkeypatch):
    prep = _prep(tmp_path)
    steps = orch.offline_steps()
    p = chunks.params(prep, steps, 2.0)
    (tmp_path / "fake").mkdir(exist_ok=True)
    seg = StreamSegment(id="ad-0.00", start=0.0, end=2.0, text={"ca": "En Goku corre."},
                        audio_url="/media/fake/ad-0.00.wav", confidence=0.9, review=False, mode="duck")
    (tmp_path / "fake" / "ad-0.00.wav").write_bytes(b"x")
    chunks._write_json(chunks._chunk_path(prep, 0, tmp_path),
                       {**chunks.ChunkResult(0, 0.0, 30.0, "done", [seg]).to_json(), "params": chunks._norm(p)})
    got = {}

    async def fake_gaps(ing, gs, st, context="", **kw):
        got.update(kw)
        return [], []
    monkeypatch.setattr(chunks, "process_gaps", fake_gaps)
    asyncio.run(chunks.process_chunk(prep, 1, steps=steps, params=p, cache_dir=tmp_path))
    assert got["sheet_hint"].endswith("Son Goku") and got["fix"] is not None
