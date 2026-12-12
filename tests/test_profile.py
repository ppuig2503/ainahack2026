"""Perfiles Breu/Extensa: ajustes del motor por petición y clave de caché."""

import asyncio
from pathlib import Path

import pytest

from backend.app import config, profile
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.events import Event
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import Shot
from backend.app.pipeline.scheduler_ad import Slot, schedule
from backend.app.pipeline.vision import VisionResult
from backend.app.pipeline import stubs
from types import SimpleNamespace


def ev(t, imp, kind="action", key=False):
    return Event(t, f"e{t}", importance=imp, kind=kind, key=key)


def test_no_active_profile_uses_config_values():
    assert profile.ACTIVE.get() is None
    assert profile.pauses_allowed() and profile.micro_pauses_allowed()
    assert profile.min_importance() == 0
    assert profile.target_per_min() == config.AD_TARGET_PER_MIN
    assert profile.min_gap() == config.min_gap()


def test_use_activates_and_restores():
    with profile.use("brief") as p:
        assert p is profile.BRIEF
        assert not profile.pauses_allowed()
        assert profile.min_importance() == 2
        assert profile.min_gap() == 2.0
    assert profile.ACTIVE.get() is None


def test_unknown_profile_is_rejected():
    with pytest.raises(ValueError):
        profile.get("enorme")


def test_extended_is_denser_than_brief():
    assert profile.EXTENDED.target_per_min > profile.BRIEF.target_per_min
    assert profile.EXTENDED.max_per_min > profile.BRIEF.max_per_min
    assert profile.EXTENDED.pauses and not profile.BRIEF.pauses


def test_brief_drops_importance_one_events():
    plan_default = schedule([ev(1, 1)], [Slot(2, 8)])
    assert len(plan_default.assignments) == 1
    with profile.use("brief"):
        assert schedule([ev(1, 1)], [Slot(2, 8)]).assignments == []
        assert len(schedule([ev(1, 2)], [Slot(2, 8)]).assignments) == 1


def test_brief_never_forces_pauses_but_extended_does():
    speech = [(0.0, 5.0), (6.0, 9.0)]
    events = [ev(1, 3)]  # importancia máxima y sin hueco
    assert schedule(events, [], speech).assignments[0].slot.pause
    with profile.use("brief"):
        assert schedule(events, [], speech).assignments == []
    with profile.use("extended"):
        assert schedule(events, [], speech).assignments[0].slot.pause


def _draft(audio_s, importance=3):
    gap = Gap(16.0, 17.1, Shot(0.0, 200.0), None, 0)
    dec = Decision(describe=True, importance=importance, review=False, confidence=0.9, tipo="accio", mode="duck")
    return orch._Draft(gap, VisionResult(description="x"), dec, "Surt corrents.",
                       SimpleNamespace(duration=audio_s, audio=b"", text="Surt corrents."), fits=False)


def test_brief_discards_what_does_not_fit_instead_of_pausing(v4):
    assert [r[3].mode for r in asyncio.run(orch._assign_modes([_draft(2.1)], None, None, {}, None))] == ["pause"]
    with profile.use("brief"):
        assert asyncio.run(orch._assign_modes([_draft(2.1)], None, None, {}, None)) == []


def test_extended_micro_pause_accepts_longer_audio(v4):
    assert not orch.micro_pause_allowed(_draft(5.5, importance=2), None)
    with profile.use("extended"):
        assert orch.micro_pause_allowed(_draft(5.5, importance=2), None)


# --- clave de caché y propagación por petición --------------------------------------------------------

def test_profile_is_part_of_manifest_cache_key(tmp_path, monkeypatch):
    video = tmp_path / "fake.mp4"
    video.write_bytes(b"x")
    from backend.app.pipeline.ingest import IngestResult
    shots = [Shot(0.0, 10.0)]
    monkeypatch.setattr(orch, "ingest", lambda p, c=None: IngestResult("fake", Path(p), tmp_path / "a.wav", 10.0, shots))
    monkeypatch.setattr(orch, "find_gaps", lambda *a, **k: [Gap(1.0, 4.0, shots[0], None, 0)])
    monkeypatch.setattr(orch, "add_opening", lambda gaps, ing: gaps)
    monkeypatch.setattr(orch, "BACKOFF", 0.0)
    seen = []

    def speak(text, max_seconds):
        seen.append(profile.ACTIVE.get())
        return stubs.AudioResult(stubs.silent_wav(0.1), 1.0, 1.0, text)

    def decide(gap, vis, context="", prev=None):
        return stubs.decide_stub(gap, vis).model_copy(update={"review": False, "confidence": 1.0})

    steps = orch.Steps(vision=orch._stub_vision, decide=decide, write=stubs.write, speak=speak)
    cache = tmp_path / "cache"
    run = lambda **kw: asyncio.run(orch.process(video, steps=steps, cache_dir=cache, **kw))  # noqa: E731
    run()
    n = len(seen)
    run()
    assert len(seen) == n  # misma configuración: de la caché
    run(profile_name="brief")
    assert len(seen) > n  # otro perfil: no reutiliza la caché
    assert seen[-1] is profile.BRIEF  # y el perfil estaba activo durante la ejecución
    n = len(seen)
    run(profile_name="brief")
    assert len(seen) == n
    run(profile_name="extended")
    assert len(seen) > n


def test_chunks_params_include_profile_only_when_given():
    from backend.app import chunks
    prep = SimpleNamespace(video_path=Path(__file__), chunk_seconds=30.0, context="", speech=None, sheet=None)
    steps = orch.offline_steps()
    base = chunks.params(prep, steps, 1.2)
    assert "profile" not in base
    assert chunks.params(prep, steps, 1.2, "brief")["profile"] == "brief"
    assert chunks.params(prep, steps, 1.2, "brief") != chunks.params(prep, steps, 1.2, "extended")
