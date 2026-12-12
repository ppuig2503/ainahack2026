"""fix_names, etiquetas fijas de personas sin nombre y su memoria entre trozos (sin red)."""

import asyncio
from dataclasses import replace

from backend.app import chunks
from backend.app.pipeline import context as ctx
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import vision as vision_mod
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.vision import Person, VisionResult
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


def test_vision_prompt_known_people():
    base = vision_mod.build_prompt(False, "")
    assert vision_mod.build_prompt(False, "", "", ()) == base and '"people"' in base
    assert "Recurring unnamed people already described" not in base
    p = vision_mod.build_prompt(False, "", "", ("the red-haired man",))
    assert "Recurring unnamed people already described" in p and "- the red-haired man" in p
    assert VisionResult.model_validate_json('{"description": "x"}').people == []


def test_write_prompt_people():
    dec = Decision(describe=True, review=False, mode="duck", confidence=0.9, importance=2, tipo="accio")
    plain = write_mod.build_prompt(VisionResult(description="x"), dec, 10)
    assert write_mod.build_prompt(VisionResult(description="x", people=[]), dec, 10) == plain
    v = VisionResult(description="the red-haired man runs", people=[Person(label="the red-haired man",
                                                                           label_ca="l'home pèl-roig")])
    user = write_mod.build_prompt(v, dec, 10)[1]["content"]
    assert "Etiquetes fixes" in user and "'the red-haired man' → «l'home pèl-roig»" in user


def _ing(tmp_path):
    shot = Shot(0, 10)
    return [Gap(1.0, 5.0, shot, None, 0)], IngestResult("v", tmp_path / "v.mp4", tmp_path / "a.wav", 10.0, [shot])


def test_process_gaps_people_known_and_fix(tmp_path):
    gaps, ing = _ing(tmp_path)
    seen = {}

    def vis(video, gap, context, frames_dir, sheet_hint="", known_people=()):
        seen["known"] = known_people
        return VisionResult(description="x", people=[Person(label="a", label_ca="l'a")])

    def old(video, gap, context, frames_dir):
        return VisionResult(description="x")

    spoken = []
    base = orch.offline_steps()

    def speak(text, max_seconds):
        spoken.append(text)
        return base.speak(text, max_seconds)

    out: list = []
    steps = replace(base, vision=vis, write=lambda v, d, b: "Goku salta.", speak=speak)
    asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp_path, known_people=("a",), people_out=out,
                                  fix=lambda t: ctx.fix_names(t, sh(), [])))
    assert seen["known"] == ("a",) and out == [{"label": "a", "label_ca": "l'a"}]
    assert spoken == ["En Son Goku salta."]
    # fix que falla -> texto sin cambiar; visión de 4 args sin known_people
    spoken.clear()

    def boom(t):
        raise RuntimeError("x")
    steps = replace(base, vision=old, write=lambda v, d, b: "Goku salta.", speak=speak)
    asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp_path, fix=boom))
    assert spoken == ["Goku salta."]


def _prep(tmp_path):
    shots = [Shot(0.0, 100.0)]
    gaps = [Gap(10.0, 14.0, shots[0], None, 0), Gap(40.0, 44.0, shots[0], None, 0),
            Gap(70.0, 74.0, shots[0], None, 0)]
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 100.0, shots)
    (tmp_path / "fake.mp4").write_bytes(b"x")
    return chunks.Prepared("fake", tmp_path / "fake.mp4", 100.0, ing, gaps, "", 30.0, sh())


def _save(prep, p, n, people, tmp_path, text="x", legacy=False):
    (tmp_path / "fake").mkdir(exist_ok=True)
    sid = f"ad-{n * 30}.00"
    (tmp_path / "fake" / f"{sid}.wav").write_bytes(b"x")
    seg = StreamSegment(id=sid, start=n * 30.0, end=n * 30.0 + 2, text={"ca": text},
                        audio_url=f"/media/fake/{sid}.wav", confidence=0.9, review=False, mode="duck")
    data = chunks.ChunkResult(n, n * 30.0, n * 30.0 + 30, "done", [seg], people=people).to_json()
    if legacy:
        data.pop("people")
    chunks._write_json(chunks._chunk_path(prep, n, tmp_path), {**data, "params": chunks._norm(p)})


def test_people_memory_between_chunks(tmp_path, monkeypatch):
    prep = _prep(tmp_path)
    steps = orch.offline_steps()
    p = chunks.params(prep, steps, 2.0)
    got = {}

    async def fake_gaps(ing, gs, st, context="", **kw):
        got.update(kw)
        kw["people_out"] += [{"label": "new", "label_ca": "el nou"}, {"label": "new", "label_ca": "el nou"}]
        return [], []
    monkeypatch.setattr(chunks, "process_gaps", fake_gaps)
    _save(prep, p, 0, [{"label": f"p{i}", "label_ca": f"el p{i}"} for i in range(6)], tmp_path)
    _save(prep, p, 1, [{"label": "p0", "label_ca": "el p0"}, {"label": "q", "label_ca": "el q"},
                       {"label": "r", "label_ca": "el r"}, {"label": "s", "label_ca": "el s"}], tmp_path)
    res = asyncio.run(chunks.process_chunk(prep, 2, steps=steps, params=p, cache_dir=tmp_path))
    assert len(got["known_people"]) == 8 and got["known_people"][-3:] == ("q", "r", "s")
    assert len(set(got["known_people"])) == 8 and "p1" not in got["known_people"]
    assert res.people == [{"label": "new", "label_ca": "el nou"}]
    assert chunks.load_chunk(prep, 2, p, tmp_path).people == res.people
    # tras un salto (parámetros distintos: ningún trozo previo válido) -> vacío
    got.clear()
    asyncio.run(chunks.process_chunk(prep, 2, steps=steps, params={**p, "x": 1}, cache_dir=tmp_path))
    assert got["known_people"] == ()


def test_old_chunk_json_without_people_loads(tmp_path):
    prep = _prep(tmp_path)
    p = chunks.params(prep, orch.offline_steps(), 2.0)
    _save(prep, p, 0, [], tmp_path, legacy=True)
    assert chunks.load_chunk(prep, 0, p, tmp_path).people == []
