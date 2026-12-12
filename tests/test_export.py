"""Exportaciones del estudio: WebVTT, JSON, pista de audio y MP4 con la AD mezclada (ffmpeg real)."""

import json
import re

import pytest

from backend.app import export, paths, studio
from studio_helpers import HAS_FFMPEG, audio_streams, duration, frame_diff, pcm, rms, tone_level
from test_studio import env, project, sample_mp4, seg, synth, upload  # noqa: F401  (fixtures y utilidades)

pytestmark = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg no instalado")


def put(client, vid, segments):
    res = client.put(f"/studio/{vid}/manifest", json={"segments": segments})
    assert res.status_code == 200, res.text


def export_file(client, vid, kind, **extra):
    res = client.post(f"/studio/{vid}/exports", json={"kind": kind, **extra})
    assert res.status_code == 200, res.text
    info = res.json()
    got = client.get(info["url"])
    assert got.status_code == 200
    return info, got


@pytest.fixture
def edited(env, project):  # noqa: F811
    """Proyecto de 6 s con una AD atenuada en 1,0-1,8 s (2 palabras) y una pausa en 3,0 (5 palabras, 2 s)."""
    vid = project["video_id"]
    duck = synth(env, vid, "Un nen surt", start=1.0)  # 3 palabras = 1,2 s
    pause = synth(env, vid, "Maria obre la porta gran", start=3.0, mode="pause")  # 5 palabras = 2,0 s
    put(env, vid, [seg("d", 1.0, duck["audio_url"], end=1.0 + duck["duration"], text="Un nen surt"),
                   seg("p", 3.0, pause["audio_url"], mode="pause", end=3.0 + pause["duration"],
                       text="Maria obre la porta <gran> & --> fi")])
    return vid, duck["duration"], pause["duration"]


def test_vtt_export(env, edited):
    vid, *_ = edited
    info, res = export_file(env, vid, "vtt")
    assert res.headers["content-type"].startswith("text/vtt")
    assert "attachment" in res.headers["content-disposition"] and info["filename"].endswith(".vtt")
    text = res.text
    assert text.startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.200\nUn nen surt")
    assert "Maria obre la porta &lt;gran> &amp; → fi" in text  # escapa lo que rompería la cue


def test_json_export_is_the_edited_manifest_without_disk_paths(env, edited):
    vid, *_ = edited
    _, res = export_file(env, vid, "json")
    data = json.loads(res.text)
    assert data["video_id"] == vid and data["profile"] == "extended"
    assert [s["mode"] for s in data["segments"]] == ["duck", "pause"]
    assert "/Users" not in res.text and "/private" not in res.text and "tmp" not in res.text


def test_audio_export_places_duck_and_pause_voice_on_original_timeline(env, edited, tmp_path):
    vid, d_duck, d_pause = edited
    info, res = export_file(env, vid, "audio", audio_format="wav")
    path = tmp_path / "ad.wav"
    path.write_bytes(res.content)
    assert duration(path) == pytest.approx(6.0, abs=0.15)
    samples = pcm(path)
    assert rms(samples, 1.1, 1.0 + d_duck - 0.1) > 0.2  # voz del duck en su sitio
    assert rms(samples, 3.1, 3.0 + d_pause - 0.1) > 0.2  # la pausa se coloca en su inicio
    assert rms(samples, 0.0, 0.9) < 0.01 and rms(samples, 2.5, 2.9) < 0.01  # silencio fuera de las AD
    assert info["filename"].endswith("veu-audiodescripcio.wav")


def test_audio_export_mp3(env, edited, tmp_path):
    vid, *_ = edited
    info, res = export_file(env, vid, "audio", audio_format="mp3")
    assert info["url"].endswith(".mp3") and res.headers["content-type"] == "audio/mpeg"
    out = tmp_path / "ad.mp3"
    out.write_bytes(res.content)
    assert duration(out) == pytest.approx(6.0, abs=0.3)


def test_mp4_export_ducks_original_freezes_frame_and_keeps_original_track(env, edited, tmp_path):
    vid, d_duck, d_pause = edited
    info, res = export_file(env, vid, "mp4")
    assert res.headers["content-type"] == "video/mp4"
    out = tmp_path / "out.mp4"
    out.write_bytes(res.content)
    assert duration(out) == pytest.approx(6.0 + d_pause, abs=0.3)  # la pausa alarga el vídeo
    assert audio_streams(out) == 2
    mix, original = pcm(out, 0), pcm(out, 1)
    base = tone_level(original, 0.2, 0.8, 1000)  # el tono original de 1 kHz
    assert base > 0.05
    assert tone_level(original, 1.3, 1.8, 1000) == pytest.approx(base, rel=0.15)  # la pista original no se atenúa
    assert tone_level(mix, 0.2, 0.8, 1000) == pytest.approx(base, rel=0.15)  # fuera de las AD, la mezcla es el original
    assert tone_level(mix, 1.3, 1.0 + d_duck - 0.1, 1000) == pytest.approx(base * 0.25, rel=0.2)  # duck al 25 %
    assert tone_level(mix, 1.3, 1.0 + d_duck - 0.1, 440) > 0.3  # y suena la voz de la AD
    # La pausa: vídeo congelado, original en silencio y solo la voz de la AD.
    freeze_a, freeze_b = 3.0 + 0.3, 3.0 + d_pause - 0.3
    assert frame_diff(out, freeze_a, freeze_b) < 1.0  # vídeo congelado durante la voz
    assert frame_diff(out, 1.5, 2.0) > 3.0  # fuera de la pausa, el vídeo se mueve
    assert frame_diff(out, 3.0 - 0.3, 3.0 + d_pause + 0.3) > 3.0  # y se reanuda después
    assert rms(original, freeze_a, freeze_b) < 0.01
    assert tone_level(mix, freeze_a, freeze_b, 440) > 0.3 and tone_level(mix, freeze_a, freeze_b, 1000) < 0.01
    # Después de la pausa, el audio original sigue sincronizado con el vídeo desplazado.
    assert tone_level(original, 3.0 + d_pause + 0.3, 3.0 + d_pause + 1.0, 1000) == pytest.approx(base, rel=0.15)


def test_mp4_export_without_pauses_keeps_the_video_stream(env, project):  # noqa: F811
    vid = project["video_id"]
    a = synth(env, vid, "Un nen surt", start=1.0)
    put(env, vid, [seg("d", 1.0, a["audio_url"], end=1.0 + a["duration"])])
    _, res = export_file(env, vid, "mp4")
    assert len(res.content) > 1000


def test_exports_are_cached_by_manifest_hash(env, edited, monkeypatch):
    vid, *_ = edited
    first = env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).json()
    again = env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).json()
    assert first["cached"] is False and again["cached"] is True and first["url"] == again["url"]
    calls = []
    monkeypatch.setattr(export, "_run", lambda cmd: calls.append(cmd))
    monkeypatch.setattr(export, "_has_audio", lambda v: True)
    # un mp4 nuevo ejecuta ffmpeg (aquí simulado, así que falla al renombrar); el mismo manifiesto lo reutilizaría
    with pytest.raises(Exception):
        export.run_export(vid, "mp4")
    assert len(calls) == 1
    # editar un texto cambia el hash
    manifest = studio.load_manifest(vid)
    s0 = manifest.segments[0].model_dump()
    s0["text"] = {"ca": "Un altre text"}
    s0["edited"] = True
    put(env, vid, [s0, manifest.segments[1].model_dump()])
    changed = env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).json()
    assert changed["url"] != first["url"] and changed["cached"] is False


def test_export_errors(env, project):  # noqa: F811
    vid = project["video_id"]
    assert env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).status_code == 409  # aún no hay manifiesto
    assert env.post(f"/studio/{vid}/exports", json={"kind": "exe"}).status_code == 422
    assert env.post(f"/studio/{vid}/exports", json={"kind": "audio", "audio_format": "ogg"}).status_code == 422
    assert env.post("/studio/no-existe-1234abcd/exports", json={"kind": "vtt"}).status_code == 404


@pytest.mark.parametrize("name", ["../project.json", "..%2fproject.json", "project.json", "a.vtt", "0123456789abcdef.exe",
                                  "0123456789abcdef.vtt", "../../0123456789abcdef.vtt", "0123456789ABCDEF.vtt"])
def test_download_only_serves_generated_exports(env, edited, name):
    vid, *_ = edited
    assert env.get(f"/studio/{vid}/exports/{name}").status_code in (404, 405)


def test_download_filename_comes_from_the_sanitized_project_name(env, sample_mp4):
    vid = upload(env, sample_mp4, name="Això és/<script>.mp4").json()["video_id"]
    a = synth(env, vid)
    put(env, vid, [seg("a", 1.0, a["audio_url"])])
    info = env.post(f"/studio/{vid}/exports", json={"kind": "vtt"}).json()
    assert re.fullmatch(r"[A-Za-z0-9_-]+-audiodescripcio\.vtt", info["filename"])


def test_ffmpeg_failure_is_reported_without_leaking_details(env, edited, monkeypatch):
    vid, *_ = edited
    paths.studio_dir(vid)
    monkeypatch.setattr(export.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1, "stderr": "/secret/path boom",
                                                                                 "stdout": ""})())
    res = env.post(f"/studio/{vid}/exports", json={"kind": "audio"})
    assert res.status_code == 500 and "secret" not in res.text


def test_mp4_export_of_a_video_without_audio_still_mixes_the_description(env, tmp_path):  # noqa: F811
    from studio_helpers import make_video

    silent = make_video(tmp_path / "mut.mp4", seconds=4.0, audio=False)
    vid = upload(env, silent).json()["video_id"]
    a = synth(env, vid, "Un nen surt", start=1.0, mode="pause")
    put(env, vid, [seg("p", 1.0, a["audio_url"], mode="pause", end=1.0 + a["duration"])])
    _, res = export_file(env, vid, "mp4")
    out = tmp_path / "out.mp4"
    out.write_bytes(res.content)
    assert audio_streams(out) == 2 and duration(out) == pytest.approx(4.0 + a["duration"], abs=0.3)
    assert tone_level(pcm(out, 0), 1.2, 1.0 + a["duration"] - 0.1, 440) > 0.3
