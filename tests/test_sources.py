"""Tests de backend.app.sources (sin red: yt-dlp se sustituye por fakes)."""

import asyncio
import dataclasses
import time

import pytest

from backend.app import sources
from backend.app.config import ROOT_DIR, settings as real_settings

YID = "abcdefghijk"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    s = dataclasses.replace(
        real_settings, yt_allowlist=frozenset({YID}), yt_max_seconds=900.0, cache_dir=tmp_path
    )
    monkeypatch.setattr(sources, "settings", s)
    return s


@pytest.fixture
def fakes(monkeypatch):
    calls = {"meta": 0, "dl": 0}

    def meta(vid):
        calls["meta"] += 1
        return {"duration": 60, "title": "T"}

    def dl(vid, dest):
        calls["dl"] += 1
        time.sleep(0.2)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")

    monkeypatch.setattr(sources, "_yt_metadata", meta)
    monkeypatch.setattr(sources, "_yt_download", dl)
    return calls


def run(coro):
    return asyncio.run(coro)


def test_not_in_allowlist(cfg, fakes):
    with pytest.raises(sources.VideoNotAllowed):
        run(sources.resolve("youtube", "zzzzzzzzzzz"))
    assert fakes["meta"] == 0


def test_empty_allowlist(cfg, fakes, monkeypatch):
    monkeypatch.setattr(sources, "settings", dataclasses.replace(cfg, yt_allowlist=frozenset()))
    with pytest.raises(sources.VideoNotAllowed):
        run(sources.resolve("youtube", YID))
    assert fakes["meta"] == 0


def test_invalid_id(cfg, fakes):
    with pytest.raises(sources.VideoNotAllowed):
        run(sources.resolve("youtube", "../etc"))


def test_too_long(cfg, fakes, monkeypatch):
    monkeypatch.setattr(sources, "_yt_metadata", lambda v: {"duration": 1000, "title": "T"})
    with pytest.raises(sources.VideoTooLong):
        run(sources.resolve("youtube", YID))
    assert fakes["dl"] == 0


def test_metadata_error(cfg, fakes, monkeypatch):
    def boom(v):
        raise RuntimeError("/secret/path stderr")

    monkeypatch.setattr(sources, "_yt_metadata", boom)
    with pytest.raises(sources.VideoUnavailable) as e:
        run(sources.resolve("youtube", YID))
    assert "/" not in e.value.message and "/secret" in e.value.detail


def test_download_error_then_retry(cfg, fakes, monkeypatch):
    good = sources._yt_download

    def boom(v, d):
        raise RuntimeError("fallo")

    monkeypatch.setattr(sources, "_yt_download", boom)
    with pytest.raises(sources.VideoUnavailable):
        run(sources.resolve("youtube", YID))
    monkeypatch.setattr(sources, "_yt_download", good)
    info = run(sources.resolve("youtube", YID))
    assert info.video_id == f"yt-{YID}" and info.path.exists()
    assert not sources._inflight


def test_concurrent_single_download(cfg, fakes):
    async def both():
        return await asyncio.gather(sources.resolve("youtube", YID), sources.resolve("youtube", YID))

    a, b = run(both())
    assert fakes["dl"] == 1
    assert a == b
    assert a.video_id == f"yt-{YID}" and a.duration == 60.0 and a.title == "T"
    assert a.path == cfg.cache_dir / "yt" / f"{YID}.mp4"


def test_existing_file_skips_download(cfg, fakes):
    dest = cfg.cache_dir / "yt" / f"{YID}.mp4"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"x")
    info = run(sources.resolve("youtube", YID))
    assert fakes["dl"] == 0 and info.path == dest


def test_local_merli():
    info = run(sources.resolve("local", "merli"))
    assert info.video_id == "merli" and info.title is None
    assert info.path == ROOT_DIR / "data/videos/merli.mp4"
    assert info.duration == pytest.approx(56.67, abs=0.1)


@pytest.mark.parametrize("vid", ["no_existeix", "../etc"])
def test_local_unavailable(vid):
    with pytest.raises(sources.VideoUnavailable) as e:
        run(sources.resolve("local", vid))
    assert "/" not in e.value.message


def test_unknown_source():
    with pytest.raises(ValueError):
        run(sources.resolve("vimeo", "x"))


def test_messages_have_no_paths():
    for c in (sources.VideoNotAllowed, sources.VideoTooLong, sources.VideoUnavailable):
        assert "/" not in c().message
