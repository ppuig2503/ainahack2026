"""Estudio de creadores: subida, contexto -> ficha, manifiesto editado, síntesis y rutas seguras."""

import dataclasses
import json
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import cache, config, main, paths, profile, sources, studio, studio_api
from backend.app.main import app
from backend.app.pipeline import context as ctx
from backend.app.schemas import Manifest
from studio_helpers import HAS_FFMPEG, duration, make_video, tone_wav

pytestmark = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg no instalado")


@pytest.fixture(scope="module")
def sample_mp4(tmp_path_factory) -> Path:
    return make_video(tmp_path_factory.mktemp("src") / "demo.mp4", seconds=6.0)


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = dataclasses.replace(config.settings, cache_dir=tmp_path / "cache", videos_dir=tmp_path / "videos",
                            upload_max_mb=5.0, upload_max_seconds=30.0, stream_offline=True)
    monkeypatch.setattr(config, "settings", s)
    monkeypatch.setattr(main, "settings", s)
    monkeypatch.setattr(sources, "settings", s)
    calls: list[str] = []

    def speaker():
        def speak(text: str) -> bytes:
            calls.append(text)
            return tone_wav(0.4 * len(text.split()))
        return speak

    monkeypatch.setattr(studio_api, "get_speaker", speaker)
    client = TestClient(app)
    client.calls = calls
    return client


def upload(client, path: Path, name: str | None = None, ctype: str = "video/mp4", **form):
    data = {"profile": "extended", **form}
    return client.post("/studio/upload", data=data, files={"file": (name or path.name, path.read_bytes(), ctype)})


@pytest.fixture
def project(env, sample_mp4):
    res = upload(env, sample_mp4, context="Una escena de prova.\nPersonatges: Pau (el nen), Maria")
    assert res.status_code == 200, res.text
    return res.json()


def synth(client, vid, text="Un nen obre la porta", start=1.0, mode="duck"):
    res = client.post(f"/studio/{vid}/synthesize", json={"text": text, "start": start, "mode": mode})
    assert res.status_code == 200, res.text
    return res.json()


def seg(sid, start, audio, mode="duck", end=None, text="Text de prova", **extra):
    return {"id": sid, "start": start, "end": end or start + 0.8, "text": {"ca": text}, "audio_url": audio,
            "confidence": 1.0, "review": False, "mode": mode, **extra}


# --- configuración y subida --------------------------------------------------------------------------------

def test_config_exposes_limits_and_profiles(env):
    body = env.get("/studio/config").json()
    assert body["max_upload_mb"] == 5.0 and body["max_upload_seconds"] == 30.0
    assert set(body["extensions"]) == {".mp4", ".mov", ".webm"}
    assert [p["id"] for p in body["profiles"]] == ["brief", "extended"]


def test_upload_creates_project_with_sheet_from_context(env, project):
    vid = project["video_id"]
    assert re.fullmatch(r"demo-[0-9a-f]{8}", vid)
    assert project["profile"] == "extended" and abs(project["duration"] - 6.0) < 0.5
    assert (paths.uploads_dir() / f"{vid}.mp4").is_file()
    sheet = ctx.VideoSheet.model_validate_json((paths.studio_dir(vid) / "sheet.json").read_text())
    assert [c.name for c in sheet.characters] == ["Pau", "Maria"]
    assert ctx._manual_sheet(vid) is not None  # el motor la usa como ficha manual
    assert env.get(f"/media/{vid}/video.mp4").status_code == 200


def test_upload_without_context_writes_no_sheet(env, sample_mp4):
    vid = upload(env, sample_mp4).json()["video_id"]
    assert not (paths.studio_dir(vid) / "sheet.json").exists()


def test_uploaded_video_resolves_as_local_source_with_its_profile(env, project):
    import asyncio

    info = asyncio.run(sources.resolve("local", project["video_id"]))
    assert info.path == paths.uploads_dir() / f"{project['video_id']}.mp4"
    assert studio.project_profile(project["video_id"]) == "extended"
    assert studio.project_profile("minut_felic_1") is None  # vídeo de demo: sin perfil


@pytest.mark.parametrize("name,ctype", [("virus.exe", "video/mp4"), ("clip.mp4", "text/plain"),
                                        ("clip.mp4", "application/octet-stream"), ("clip", "video/mp4"),
                                        ("clip.mkv", "video/x-matroska"), (".mp4", "video/mp4")])
def test_upload_rejects_wrong_type(env, sample_mp4, name, ctype):
    assert upload(env, sample_mp4, name=name, ctype=ctype).status_code == 415


def test_upload_rejects_content_that_is_not_a_video(env, tmp_path):
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"MZ\x90\x00 esto no es un video" * 100)
    assert upload(env, fake).status_code == 415
    assert not list(paths.uploads_dir().glob("*"))  # no deja restos


def test_upload_rejects_container_that_does_not_match_extension(env, sample_mp4):
    assert upload(env, sample_mp4, name="clip.webm", ctype="video/webm").status_code == 415


def test_upload_rejects_empty_file(env, tmp_path):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    assert upload(env, empty).status_code in (415, 422)


def test_upload_rejects_too_large(env, sample_mp4, monkeypatch):
    small = dataclasses.replace(config.settings, upload_max_mb=0.001)
    monkeypatch.setattr(config, "settings", small)
    monkeypatch.setattr(main, "settings", small)
    res = upload(env, sample_mp4)
    assert res.status_code == 413 and "límit" in res.json()["detail"]
    assert not list(paths.uploads_dir().glob("*")) if paths.uploads_dir().exists() else True


def test_upload_rejects_too_long(env, sample_mp4, monkeypatch):
    short = dataclasses.replace(config.settings, upload_max_seconds=2.0)
    monkeypatch.setattr(config, "settings", short)
    res = upload(env, sample_mp4)
    assert res.status_code == 413 and "min" in res.json()["detail"]
    assert not list(paths.uploads_dir().glob("*"))


def test_upload_rejects_bad_profile_and_long_context(env, sample_mp4):
    assert upload(env, sample_mp4, profile="enorme").status_code == 422
    assert upload(env, sample_mp4, context="x" * (studio.CONTEXT_MAX_CHARS + 1)).status_code == 422


@pytest.mark.parametrize("name", ["../../etc/passwd.mp4", "..\\..\\evil.mp4", "a b/ñandúç.mp4",
                                  "x" * 300 + ".mp4", "%2e%2e%2fhack.mp4"])
def test_upload_filename_is_sanitized(env, sample_mp4, name):
    res = upload(env, sample_mp4, name=name)
    assert res.status_code == 200, res.text
    vid = res.json()["video_id"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}-[0-9a-f]{8}", vid)
    assert [p.name for p in paths.uploads_dir().glob("*")] == [f"{vid}.mp4"]
    assert not (paths.uploads_dir().parent.parent / "passwd.mp4").exists()


def test_upload_mov_is_converted_to_mp4(env, tmp_path):
    mov = make_video(tmp_path / "clip.mov", seconds=2.0, extra=["-c:v", "libx264", "-pix_fmt", "yuv420p",
                                                                "-c:a", "aac", "-shortest", "-f", "mov"])
    res = upload(env, mov, ctype="video/quicktime")
    assert res.status_code == 200, res.text
    assert duration(paths.uploads_dir() / f"{res.json()['video_id']}.mp4") == pytest.approx(2.0, abs=0.4)


def test_upload_webm_is_converted_to_mp4(env, tmp_path):
    webm = make_video(tmp_path / "clip.webm", seconds=2.0, extra=["-c:v", "libvpx", "-c:a", "libopus", "-shortest"])
    res = upload(env, webm, ctype="video/webm")
    assert res.status_code == 200, res.text
    assert (paths.uploads_dir() / f"{res.json()['video_id']}.mp4").is_file()


def test_upload_without_declared_length_is_refused(env):
    res = env.post("/studio/upload", content=iter([b"abc"]), headers={"content-type": "multipart/form-data; boundary=x",
                                                                "transfer-encoding": "chunked"})
    assert res.status_code in (411, 422)


def test_projects_list_and_state(env, project):
    listed = env.get("/studio/projects").json()
    assert [p["video_id"] for p in listed] == [project["video_id"]]
    state = env.get(f"/studio/{project['video_id']}").json()
    assert state["project"]["profile"] == "extended" and state["has_manifest"] is False


# --- contexto libre -> ficha ------------------------------------------------------------------------------

def test_sheet_from_text_marks_named_characters_as_reliable():
    sheet = ctx.sheet_from_text("Una sèrie. Personatges: Pau (el nen), Maria, l'àvia Rosa i en Joan.")
    assert [c.name for c in sheet.characters] == ["Pau", "Maria", "Rosa", "Joan"]
    assert sheet.characters[0].appearance == "el nen" and sheet.characters[2].appearance == "àvia"
    assert all(c.confidence >= config.CONTEXT_MIN_CONFIDENCE for c in sheet.characters)
    assert ctx.writer_names(sheet) == ["Pau", "Maria", "Rosa", "Joan"]
    assert "creator" in ctx.vision_hint(sheet) and "Pau: el nen" in ctx.vision_hint(sheet)


def test_sheet_from_text_one_line_per_character_and_plain_summary():
    sheet = ctx.sheet_from_text("Pau: el nen de la gorra\nMaria - la seva germana\nEs fa de nit.")
    assert [(c.name, c.appearance) for c in sheet.characters] == [("Pau", "el nen de la gorra"),
                                                                   ("Maria", "la seva germana")]
    plain = ctx.sheet_from_text("Una casa de poble al matí.")
    assert plain.characters == [] and "Una casa de poble" in ctx.vision_hint(plain)
    assert ctx.sheet_from_text("   ") is None


def test_sheet_from_text_does_not_invent_names():
    assert ctx.sheet_from_text("Passen coses al carrer, i ell corre molt.").characters == []


def test_context_changes_the_cache_digest():
    a, b = ctx.sheet_from_text("Personatges: Pau"), ctx.sheet_from_text("Personatges: Pau, Maria")
    assert ctx.sheet_digest(a) != ctx.sheet_digest(b)


# --- manifiesto editado ------------------------------------------------------------------------------------

def test_manifest_put_get_and_original(env, project):
    vid = project["video_id"]
    assert env.get(f"/studio/{vid}/manifest").status_code == 404
    a, b = synth(env, vid, start=1.0), synth(env, vid, "Maria surt corrents", start=3.0)
    first = {"segments": [seg("ad-3.00", 3.0, b["audio_url"]), seg("ad-1.00", 1.0, a["audio_url"])], "initial": True}
    res = env.put(f"/studio/{vid}/manifest", json=first)
    assert res.status_code == 200, res.text
    assert [s["id"] for s in res.json()["segments"]] == ["ad-1.00", "ad-3.00"]  # se ordena por inicio
    edited = {"segments": [seg("ad-1.00", 1.2, a["audio_url"], text="Un nen obre la porta", edited=True)]}
    assert env.put(f"/studio/{vid}/manifest", json=edited).status_code == 200
    got = env.get(f"/studio/{vid}/manifest").json()
    assert [(s["id"], s["start"], s["edited"]) for s in got["segments"]] == [("ad-1.00", 1.2, True)]
    assert env.get(f"/studio/{vid}").json()["can_restore"] is True
    restored = env.post(f"/studio/{vid}/manifest/restore").json()
    assert [s["id"] for s in restored["segments"]] == ["ad-1.00", "ad-3.00"]
    assert env.get(f"/studio/{vid}/manifest").json()["segments"][0]["start"] == 1.0


def test_restore_without_original_is_404(env, project):
    assert env.post(f"/studio/{project['video_id']}/manifest/restore").status_code == 404


def test_edits_survive_reprocessing(env, project, sample_mp4):
    """El manifiesto del motor (caché) y el editado son ficheros distintos: reprocesar no pisa las ediciones."""
    vid = project["video_id"]
    a = synth(env, vid)
    env.put(f"/studio/{vid}/manifest", json={"segments": [seg("ad-1.00", 1.0, a["audio_url"], text="Meu", edited=True)]})
    before = (paths.studio_dir(vid) / "edited.json").read_text()
    engine = Manifest(video_id=vid, duration=6.0, segments=[])
    cache.save(engine, paths.uploads_dir() / f"{vid}.mp4", {"force": True}, {})  # el motor reescribe su caché
    assert (paths.studio_dir(vid) / "edited.json").read_text() == before
    assert env.get(f"/studio/{vid}/manifest").json()["segments"][0]["text"]["ca"] == "Meu"


def test_manifest_warns_when_duck_overlaps_dialogue_or_other_ad(env, project):
    vid = project["video_id"]
    (paths.studio_dir(vid) / "speech.json").write_text(json.dumps([[0.0, 2.0], [4.0, 5.0]]))
    a = synth(env, vid, "Un nen obre la porta i entra a casa")  # 2,8 s
    segs = [seg("a", 1.0, a["audio_url"], end=3.8), seg("b", 3.5, a["audio_url"], end=4.3, mode="pause")]
    res = env.put(f"/studio/{vid}/manifest", json={"segments": segs}).json()
    assert {(w["id"], w["code"]) for w in res["warnings"]} == {("a", "overlaps_dialogue"), ("a", "overlaps_ad")}


@pytest.mark.parametrize("mutate,code", [
    (lambda s: s.update(start=99.0, end=100.0), 422),                      # después del final del vídeo
    (lambda s: s.update(end=7.0), 422),                                    # duck que acaba fuera del vídeo
    (lambda s: s.update(end=s["start"]), 422),                             # end <= start
    (lambda s: s.update(text={"ca": "  "}), 422),                          # texto vacío
    (lambda s: s.update(text={"ca": "x" * 401}), 422),                     # texto demasiado largo
    (lambda s: s.update(id="../x"), 422),                                  # id con barras
    (lambda s: s.update(mode="volar"), 422),
    (lambda s: s.update(sorpresa=1), 422),                                 # campos extra
])
def test_manifest_rejects_invalid_segments(env, project, mutate, code):
    vid = project["video_id"]
    s = seg("a", 5.5, synth(env, vid)["audio_url"], end=6.0)
    mutate(s)
    assert env.put(f"/studio/{vid}/manifest", json={"segments": [s]}).status_code == code


def test_manifest_rejects_duplicate_ids_and_too_many_segments(env, project):
    vid = project["video_id"]
    url = synth(env, vid)["audio_url"]
    assert env.put(f"/studio/{vid}/manifest", json={"segments": [seg("a", 1, url), seg("a", 2, url)]}).status_code == 422
    many = [seg(f"s{i}", 0.01 * i, url, end=0.01 * i + 0.005) for i in range(studio.MAX_SEGMENTS + 1)]
    assert env.put(f"/studio/{vid}/manifest", json={"segments": many}).status_code == 422


@pytest.mark.parametrize("url", ["/media/../../../etc/passwd", "/etc/passwd", "/media//etc/passwd.wav",
                                 "/media/%2e%2e/x.wav", "/media/studio/../other/ed-x.wav", "/media/other-1/ad1.wav",
                                 "/media/{vid}/../../secret.wav", "/media/{vid}/.hidden.wav", "/media/{vid}\\x.wav",
                                 "http://evil.example/x.wav", "/media/{vid}/ad1.mp4", "", "/media/{vid}/nope.wav"])
def test_manifest_rejects_audio_paths_outside_the_project(env, project, url):
    vid = project["video_id"]
    url = url.replace("{vid}", vid)
    assert env.put(f"/studio/{vid}/manifest", json={"segments": [seg("a", 1.0, url)]}).status_code == 422


def test_manifest_rejects_audio_of_another_project(env, project, sample_mp4):
    other = upload(env, sample_mp4).json()["video_id"]
    foreign = synth(env, other)["audio_url"]
    vid = project["video_id"]
    assert env.put(f"/studio/{vid}/manifest", json={"segments": [seg("a", 1.0, foreign)]}).status_code == 422


def test_audio_file_accepts_engine_and_studio_audio(env, project):
    vid = project["video_id"]
    engine = config.settings.cache_dir / vid
    engine.mkdir(parents=True, exist_ok=True)
    (engine / "ad-1.00.wav").write_bytes(tone_wav(0.5))
    assert studio.audio_file(vid, f"/media/{vid}/ad-1.00.wav") == (engine / "ad-1.00.wav").resolve()
    assert studio.audio_file(vid, synth(env, vid)["audio_url"]).is_file()


@pytest.mark.parametrize("vid", ["a b", ".hidden", "%2e%2e", "x" * 200, "ñ", "no-existe-1234abcd"])
def test_unknown_or_unsafe_project_ids_are_not_found(env, vid):
    for path in (f"/studio/{vid}", f"/studio/{vid}/manifest", f"/studio/{vid}/exports/{'a' * 16}.vtt"):
        assert env.get(path).status_code == 404
    assert env.post(f"/studio/{vid}/synthesize", json={"text": "hola"}).status_code == 404
    assert env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).status_code == 404


def test_paths_refuse_unsafe_ids():
    for bad in ("..", "../x", "a/b", ""):
        with pytest.raises(ValueError):
            paths.studio_dir(bad)


# --- síntesis ----------------------------------------------------------------------------------------------

def test_synthesize_stores_audio_and_reports_fit(env, project):
    vid = project["video_id"]
    (paths.studio_dir(vid) / "speech.json").write_text(json.dumps([[2.0, 3.0]]))
    ok = synth(env, vid, "Un nen", start=0.0)  # 0,8 s: cabe antes del diálogo
    assert ok["fits"] and not ok["suggest_pause"] and ok["free_seconds"] == 2.0
    assert ok["audio_url"].startswith(f"/media/studio/{vid}/ed-") and ok["duration"] == pytest.approx(0.8, abs=0.01)
    clash = synth(env, vid, "Un nen obre la porta de casa", start=1.0)  # 2,4 s: pisa el diálogo
    assert not clash["fits"] and clash["suggest_pause"] and clash["overlap_seconds"] == pytest.approx(1.0, abs=0.05)
    paused = synth(env, vid, "Un nen obre la porta de casa", start=1.0, mode="pause")
    assert paused["fits"] and not paused["suggest_pause"]
    assert (paths.studio_dir(vid) / Path(paused["audio_url"]).name).is_file()


def test_synthesize_same_text_reuses_file_and_normalizes_spaces(env, project):
    vid = project["video_id"]
    a = synth(env, vid, "  Un   nen  ")
    b = synth(env, vid, "Un nen")
    assert a["audio_url"] == b["audio_url"] and a["text"] == "Un nen"


@pytest.mark.parametrize("body", [{"text": ""}, {"text": "   "}, {"text": "x" * 900}, {"text": "hola", "start": -1},
                                  {"text": "hola", "start": 99}, {"text": "hola", "mode": "volar"}])
def test_synthesize_validates_input(env, project, body):
    assert env.post(f"/studio/{project['video_id']}/synthesize", json=body).status_code == 422


def test_synthesize_reports_missing_key_and_tts_failure(env, project, monkeypatch):
    from backend.app.clients.aina import MissingAinaKeyError

    def no_key():
        raise MissingAinaKeyError()

    monkeypatch.setattr(studio_api, "get_speaker", lambda: lambda t: no_key())
    assert env.post(f"/studio/{project['video_id']}/synthesize", json={"text": "hola"}).status_code == 503
    monkeypatch.setattr(studio_api, "get_speaker", lambda: lambda t: (_ for _ in ()).throw(RuntimeError("boom")))
    res = env.post(f"/studio/{project['video_id']}/synthesize", json={"text": "hola"})
    assert res.status_code == 502 and "boom" not in res.text


def test_fit_report_unit():
    speech = [(2.0, 3.0), (5.0, 6.0)]
    assert studio.fit_report(3.1, 1.5, "duck", speech)["fits"]
    assert studio.fit_report(1.5, 1.0, "duck", speech)["overlap_seconds"] == 0.5
    assert studio.fit_report(2.5, 1.0, "duck", speech)["free_seconds"] == 0.0
    assert studio.free_seconds(3.5, speech, 100) == 1.5 and studio.free_seconds(7.0, speech, 100) == 100
    assert studio.fit_report(2.0, 5.0, "pause", speech)["fits"]
