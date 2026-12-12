"""Contexto del vídeo (ficha de obra y personajes): todo sin red."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.app import chunks
from backend.app.pipeline import context as ctx
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline import vision as vision_mod
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.vision import VisionResult
from backend.app.schemas import StreamSegment

VTT = """WEBVTT
Kind: captions
Language: ca

00:00:01.000 --> 00:00:03.000
<c>Hola, Goku.</c>

00:00:03.000 --> 00:00:05.000
Hola, Goku.
Vegeta ve.
"""

SHEET_JSON = json.dumps({
    "work": "Bola de Drac Z", "summary": "Vegeta parla.", "setting": "Terra", "tone": "epic",
    "characters": [
        {"name": "Goku", "name_ca": "Son Goku", "appearance": "spiky black hair, orange gi", "confidence": 0.9},
        {"name": "Vegeta", "name_ca": "Vegeta", "appearance": "short flame-like hair, armor", "confidence": 0.8},
        {"name": "Yamcha", "name_ca": "Yamcha", "appearance": "scar", "confidence": 0.3},
    ]})


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Directorios aislados y ffmpeg/Gemini falsos."""
    fake = SimpleNamespace(**{a: tmp_path / a for a in ("cache_dir", "context_dir", "videos_dir")})
    monkeypatch.setattr(ctx, "settings", fake)
    calls = {"gemini": 0}
    monkeypatch.setattr(ctx, "_extract_one", lambda v, t, out: out.write_bytes(b"jpg"))

    def fake_describe(images, prompt, response_schema=None):
        calls["gemini"] += 1
        calls["prompt"], calls["n_images"] = prompt, len(images)
        return SHEET_JSON
    monkeypatch.setattr(ctx, "describe_images", fake_describe)
    monkeypatch.setattr(ctx, "fetch_youtube_metadata", lambda yid: {"title": "Vegeta sobre Son Goku"})
    return calls


REAL_FETCH = ctx.fetch_youtube_metadata


def sheet():
    return ctx.VideoSheet.model_validate_json(SHEET_JSON)


def test_metadata_and_subtitles_parsing():
    assert ctx.subtitles_to_text(VTT) == "Hola, Goku. Vegeta ve."
    j3 = json.dumps({"events": [{"segs": [{"utf8": "Bon dia"}]}, {"segs": [{"utf8": "Bon dia"}]}]})
    assert ctx.subtitles_to_text(j3, "json3") == "Bon dia"
    info = {"title": "T", "description": "d" * 5000, "uploader": "Canal", "tags": ["a"], "categories": ["x"],
            "chapters": [{"title": "Intro", "start_time": 0}], "language": "ca",
            "subtitles": {"ca": [{"ext": "vtt", "url": "http://x/s.vtt"}]}}
    meta = ctx.meta_from_info(info, fetch=lambda url: VTT)
    assert meta["channel"] == "Canal" and len(meta["description"]) == ctx.DESC_MAX_CHARS
    assert meta["subtitles_text"] == "Hola, Goku. Vegeta ve." and meta["chapters"][0]["title"] == "Intro"
    auto = {"automatic_captions": {"ca": [{"ext": "vtt", "url": "u"}]}}
    assert ctx.meta_from_info(auto, fetch=lambda url: VTT)["subtitles_text"]
    def boom(url):
        raise OSError("sin red")
    assert ctx.meta_from_info({"subtitles": info["subtitles"]}, fetch=boom)["subtitles_text"] == ""


def test_youtube_metadata_cached(env, monkeypatch):
    info = {"title": "T", "subtitles": {"es": [{"ext": "vtt", "url": "u"}]}}
    monkeypatch.setattr(ctx, "fetch_youtube_metadata", REAL_FETCH)
    monkeypatch.setattr(ctx, "_ytdlp_info", lambda yid: info)
    assert ctx.fetch_youtube_metadata("abcdefghijk")["subtitles_text"] == ""  # solo ca cuenta
    monkeypatch.setattr(ctx, "_ytdlp_info", lambda yid: 1 / 0)
    assert ctx.fetch_youtube_metadata("abcdefghijk")["title"] == "T"  # de la caché .meta.json
    assert (ctx.settings.cache_dir / "yt" / "abcdefghijk.meta.json").is_file()


def test_build_and_cache(env, tmp_path):
    vid = tmp_path / "v.mp4"
    s = ctx.load_or_build_sheet("yt-abcdefghijk", vid, 100.0, use_gemini=True)
    assert s.source == "auto" and s.work == "Bola de Drac Z" and env["gemini"] == 1
    assert env["n_images"] == 4 and "Do not invent" in env["prompt"] and "Vegeta sobre Son Goku" in env["prompt"]
    again = ctx.load_or_build_sheet("yt-abcdefghijk", vid, 100.0, use_gemini=True)
    assert again == s and env["gemini"] == 1  # caché


def test_no_gemini_no_meta_local(env, tmp_path):
    assert ctx.load_or_build_sheet("yt-abcdefghijk", tmp_path / "v.mp4", 10, use_gemini=False) is None
    assert ctx.load_or_build_sheet("local", tmp_path / "v.mp4", 10, use_gemini=True) is None
    assert env["gemini"] == 0
    # local con .info.json de yt-dlp
    ctx.settings.videos_dir.mkdir(parents=True)
    (ctx.settings.videos_dir / "local.info.json").write_text(json.dumps({"title": "Dragon Ball"}))
    assert ctx.load_or_build_sheet("local", tmp_path / "v.mp4", 10, use_gemini=True).work == "Bola de Drac Z"


def test_manual_sheet_has_priority(env, tmp_path):
    ctx.settings.context_dir.mkdir(parents=True)
    (ctx.settings.context_dir / "yt-abcdefghijk.json").write_text(
        json.dumps({"work": "Manual", "characters": [{"name": "A", "confidence": 1}], "source": "auto"}))
    s = ctx.load_or_build_sheet("yt-abcdefghijk", tmp_path / "v.mp4", 10, use_gemini=True)
    assert s.work == "Manual" and s.source == "manual" and env["gemini"] == 0
    # también sin Gemini
    assert ctx.load_or_build_sheet("yt-abcdefghijk", tmp_path / "v.mp4", 10, use_gemini=False).source == "manual"


def test_never_raises(env, monkeypatch, tmp_path):
    monkeypatch.setattr(ctx, "describe_images", lambda *a, **k: "no json")
    assert ctx.load_or_build_sheet("yt-abcdefghijk", tmp_path / "v.mp4", 10, use_gemini=True) is None
    monkeypatch.setattr(ctx, "fetch_youtube_metadata", lambda yid: 1 / 0)
    assert ctx.load_or_build_sheet("yt-abcdefghijk", tmp_path / "v.mp4", 10, use_gemini=True) is None
    assert ctx.load_or_build_sheet("../x", tmp_path / "v.mp4", 10, use_gemini=True) is None
    ctx.settings.context_dir.mkdir(parents=True)
    (ctx.settings.context_dir / "bad.json").write_text("{")
    assert ctx.load_or_build_sheet("bad", tmp_path / "v.mp4", 10, use_gemini=True) is None


def test_confidence_threshold():
    s = sheet()
    assert ctx.writer_names(s) == ["Son Goku", "Vegeta"]
    hint = ctx.vision_hint(s)
    assert "Goku: spiky black hair" in hint and "Yamcha" not in hint and "Bola de Drac Z" in hint
    assert ctx.vision_hint(None) == "" and ctx.writer_names(None) == []
    assert ctx.vision_hint(ctx.VideoSheet()) == ""


def test_vision_prompt_with_and_without_sheet():
    base = vision_mod.build_prompt(True, "ctx")
    assert vision_mod.build_prompt(True, "ctx", "") == base
    assert "Never identify people by their face" in base and "DISTINCTIVE" in base
    hinted = vision_mod.build_prompt(True, "ctx", ctx.vision_hint(sheet()))
    assert "Name a listed character ONLY when" in hinted and "Never name anyone not in the list" in hinted
    assert "Never identify people by their face" not in hinted and "Known characters" in hinted


def test_write_prompt_with_and_without_names():
    vis = VisionResult(description="Goku punches.")
    dec = Decision(describe=True, review=False, mode="duck", confidence=0.9, importance=2, tipo="accio")
    plain = write_mod.build_prompt(vis, dec, 10)
    assert write_mod.build_prompt(vis, dec, 10, ()) == plain
    named = write_mod.build_prompt(vis, dec, 10, ("Son Goku", "Vegeta"))
    assert "Son Goku, Vegeta" in named[1]["content"] and "«en Goku»" in named[1]["content"]
    assert named[0]["content"].startswith(write_mod.SYSTEM_PROMPT) and named[0] != plain[0]
    assert stubs.write(vis, dec, 10, names=("Son Goku",)) == "Goku punches."


# --- fontanería: process_gaps y memoria entre trozos ------------------------------

def test_process_gaps_passes_hint_only_when_non_empty(tmp_path):
    seen = {}

    def vis4(video, gap, context, frames_dir):  # firma antigua de 4 args
        return VisionResult(description="x")

    def vis_hint(video, gap, context, frames_dir, sheet_hint=""):
        seen["hint"] = sheet_hint
        return VisionResult(description="x")

    def write(v, d, b, names=()):
        seen["names"] = names
        return "text"

    shot = Shot(0, 10)
    gaps = [Gap(1.0, 5.0, shot, None, 0)]
    ing = IngestResult("v", tmp_path / "v.mp4", tmp_path / "a.wav", 10.0, [shot])
    base = orch.offline_steps()

    def run(vision, w, **kw):
        steps = replace(base, vision=vision, write=w)
        return asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp_path, **kw))

    run(vis4, stubs.write)  # sin hint: no pasa kwargs
    run(vis_hint, write, sheet_hint="HINT", names=("Son Goku",))
    assert seen == {"hint": "HINT", "names": ("Son Goku",)}


def _prep(tmp_path, sh):
    shots = [Shot(0.0, 70.0)]
    gaps = [Gap(10.0, 14.0, shots[0], None, 0), Gap(40.0, 44.0, shots[0], None, 0)]
    ing = IngestResult("fake", tmp_path / "fake.mp4", tmp_path / "a.wav", 70.0, shots)
    (tmp_path / "fake.mp4").write_bytes(b"x")
    return chunks.Prepared("fake", tmp_path / "fake.mp4", 70.0, ing, gaps, "", 30.0, sh)


def test_memory_between_chunks(tmp_path, monkeypatch):
    prep = _prep(tmp_path, sheet())
    steps = orch.offline_steps()
    p = chunks.params(prep, steps, 2.0)
    assert p["sheet"] == ctx.sheet_digest(sheet()) and chunks.params(_prep(tmp_path, None), steps, 2.0)["sheet"] is None
    got = {}

    async def fake_gaps(ing, gs, st, context="", **kw):
        got.update(kw)
        return [], []
    monkeypatch.setattr(chunks, "process_gaps", fake_gaps)

    # trozo 0 anterior terminado en caché con "Son Goku"
    (tmp_path / "fake").mkdir()
    (tmp_path / "fake" / "ad-10.00.wav").write_bytes(b"x")
    seg = StreamSegment(id="ad-10.00", start=10.0, end=14.0, text={"ca": "En Son Goku salta."},
                        audio_url="/media/fake/ad-10.00.wav", confidence=0.9, review=False, mode="duck")
    prev = chunks.ChunkResult(0, 0.0, 30.0, "done", [seg])
    chunks._write_json(chunks._chunk_path(prep, 0, tmp_path), {**prev.to_json(), "params": chunks._norm(p)})
    asyncio.run(chunks.process_chunk(prep, 1, steps=steps, params=p, cache_dir=tmp_path))
    assert got["sheet_hint"].endswith("Already introduced to the listener: Son Goku")
    assert got["names"] == ("Son Goku", "Vegeta")
    # tras un salto (trozo 2 sin trozos 0/1 válidos para este p) -> sin memoria
    got.clear()
    p2 = {**p, "x": 1}
    p3 = {**p, "x": 2}
    asyncio.run(chunks.process_chunk(prep, 1, steps=steps, params=p2, cache_dir=tmp_path))
    assert "Already introduced" not in got["sheet_hint"] and "Known characters" in got["sheet_hint"]
    # sin ficha: hint vacío
    got.clear()
    asyncio.run(chunks.process_chunk(_prep(tmp_path, None), 1, steps=steps, params=p3, cache_dir=tmp_path))
    assert got["sheet_hint"] == "" and got["names"] == ()
