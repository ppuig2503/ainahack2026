"""Visión por vídeo del motor de eventos: clip, caché, tiempos, logos, guarda de texto y VISION_INPUT (sin red)."""

import json
from pathlib import Path

import pytest

from backend.app import config
from backend.app.pipeline import events as ev
from backend.app.pipeline import events_video as evv
from backend.app.pipeline.events import Event, parse_events

WINDOW = (60.0, 90.0)


def raw(*items):
    return json.dumps({"events": list(items)})


def item(t, desc="A girl smiles", **kw):
    return {"t": t, "description": desc, "on_screen_text": "", "importance": 2, "place": "kitchen",
            "people": [], "visible_expressions": [], **kw}


def test_clip_command_params():
    cmd = evv.clip_command(Path("v.mp4"), WINDOW, Path("o.mp4"))
    assert "-an" in cmd and cmd[cmd.index("-ss") + 1] == "60.000" and cmd[cmd.index("-t") + 1] == "30.000"
    assert f"scale=-2:{config.EVENTS_VIDEO_HEIGHT}" in cmd and "libx264" in cmd


def fake_ffmpeg(size, calls):
    def run(cmd, what):
        calls.append(cmd)
        Path(cmd[-2]).write_bytes(b"x" * size)
    return run


def test_window_clip_is_cached(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(evv, "_run_ffmpeg", fake_ffmpeg(1000, calls))
    a = evv.window_clip(tmp_path / "v.mp4", WINDOW, tmp_path / "clips")
    b = evv.window_clip(tmp_path / "v.mp4", WINDOW, tmp_path / "clips")
    assert a == b and a.exists() and len(calls) == 1


def test_window_clip_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(evv, "_run_ffmpeg", fake_ffmpeg(int(config.EVENTS_VIDEO_MAX_MB * 1e6) + 1, []))
    with pytest.raises(evv.ClipTooLarge):
        evv.window_clip(tmp_path / "v.mp4", WINDOW, tmp_path / "clips")


def test_relative_times_become_absolute_and_expressions_kept():
    got = parse_events(raw(item(5, visible_expressions=[" smiles ", ""]), item(40)), WINDOW, offset=WINDOW[0])
    assert [e.t for e in got] == [65.0]  # 40 s relativo = 100 s: fuera de la ventana
    assert got[0].visible_expressions == ("smiles",)
    assert Event.from_dict(got[0].to_dict()) == got[0]


@pytest.mark.parametrize("logo", ["3cat", "Super3", "TV 3", "3Cat"])
def test_channel_logos_are_ignored(logo):
    assert parse_events(raw(item(5, on_screen_text=logo)), WINDOW, offset=60)[0].on_screen_text == ""
    assert parse_events(raw(item(5, on_screen_text="BENVINGUTS")), WINDOW, offset=60)[0].on_screen_text == "BENVINGUTS"


def test_text_guard_keeps_confirmed_and_drops_unconfirmed():
    events = [Event(61, "a", on_screen_text="HOLA"), Event(62, "b", on_screen_text="FALS"), Event(63, "c")]
    got = evv.guard_text(events, Path("v.mp4"), Path("f"), check=lambda v, t, text, d: text == "HOLA")
    assert [e.on_screen_text for e in got] == ["HOLA", "", ""]


def test_text_guard_drops_when_check_fails():
    def boom(*a):
        raise RuntimeError("x")
    assert evv.guard_text([Event(61, "a", on_screen_text="HOLA")], Path("v"), Path("f"), check=boom)[0].on_screen_text == ""


def test_prompt_mentions_relative_time_expressions_and_logos():
    p = evv.build_video_prompt(WINDOW, "[1:02] hola")
    assert "FROM THE START OF THE CLIP" in p and "visible_expressions" in p and "Super3" in p
    assert "[1:02] hola" in p and "at most 6" in p


def test_vision_input_switch(tmp_path, monkeypatch):
    used = []
    monkeypatch.setattr(evv, "describe_events_video", lambda *a: used.append("video") or [Event(61, "v")])
    monkeypatch.setattr(ev, "events_grid", lambda *a: used.append("grid") or tmp_path / "g.jpg")
    monkeypatch.setattr(ev, "describe_images", lambda *a, **k: raw(item(61, "g")))
    monkeypatch.setattr(config, "VISION_INPUT", "video")
    assert ev.describe_events(tmp_path / "v.mp4", WINDOW, (), "", tmp_path)[0].description == "v"
    monkeypatch.setattr(config, "VISION_INPUT", "grid")
    assert ev.describe_events(tmp_path / "v.mp4", WINDOW, (), "", tmp_path)[0].description == "g"
    assert used == ["video", "grid"]


def test_video_falls_back_to_grid_when_clip_too_large(tmp_path, monkeypatch):
    def too_big(*a):
        raise evv.ClipTooLarge("grande")
    monkeypatch.setattr(evv, "describe_events_video", too_big)
    monkeypatch.setattr(ev, "events_grid", lambda *a: tmp_path / "g.jpg")
    monkeypatch.setattr(ev, "describe_images", lambda *a, **k: raw(item(61, "g")))
    monkeypatch.setattr(config, "VISION_INPUT", "video")
    assert ev.describe_events(tmp_path / "v.mp4", WINDOW, (), "", tmp_path)[0].description == "g"
