"""Diálogo con tiempos y fact check (sin red)."""

import asyncio
from pathlib import Path

from backend.app.pipeline import dialogue as dlg
from backend.app.pipeline import orchestrator as orch
from backend.app.pipeline import stubs
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.dialogue import DialogueLine
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import IngestResult, Shot
from backend.app.pipeline.vision import VisionResult

SHOT = Shot(0.0, 100.0)


def test_merge_close_regions_and_split_long_ones():
    assert dlg.merge_regions([(0, 1), (1.4, 2), (3, 4)]) == [(0, 2), (3, 4)]
    parts = dlg.split_region((0.0, 60.0))
    assert len(parts) == 3 and parts[0] == (0.0, 20.0) and parts[-1][1] == 60.0
    assert dlg.dialogue_regions([(0, 0.1), (5, 6)]) == [(5, 6)]  # el diminuto se descarta


def test_lazy_region_selection_by_window():
    gap = Gap(40.0, 44.0, SHOT, None, 0, look_from=30.0)
    regions = [(0, 10), (20, 26), (27, 31), (35, 38), (50, 60)]
    assert dlg.regions_for(regions, [gap]) == [(20, 26), (27, 31), (35, 38)]  # ventana [25, 44]


def test_transcribe_cached_reuses_and_skips_failures(tmp_path):
    calls = []

    def fn(audio, a, b):
        calls.append((a, b))
        if a == 9:
            raise RuntimeError("500")
        return " Hola. "

    first = dlg.transcribe_cached(fn, Path("a.wav"), tmp_path, (1.0, 2.0))
    again = dlg.transcribe_cached(fn, Path("a.wav"), tmp_path, (1.0, 2.0))
    assert first == again == DialogueLine(1.0, 2.0, "Hola.") and calls == [(1.0, 2.0)]
    assert dlg.transcribe_cached(fn, Path("a.wav"), tmp_path, (9.0, 10.0)) is None


def test_lines_in_window_keeps_latest_words():
    lines = [DialogueLine(0, 5, "un dos tres"), DialogueLine(6, 9, "quatre cinc"), DialogueLine(30, 31, "fora")]
    assert dlg.lines_in_window(lines, 0, 10) == "un dos tres quatre cinc"
    assert dlg.lines_in_window(lines, 0, 10, max_words=2) == "quatre cinc"
    assert dlg.lines_in_window([], 0, 10) == ""


def _run(steps, speech, tmp, gaps):
    ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 100.0, [SHOT])
    return asyncio.run(orch.process_gaps(ing, gaps, steps, cache_dir=tmp, speech=speech))


def _steps(factcheck=None, rewrite=None, region=None, seen=None):
    def vision(video, gap, context, frames_dir):
        if seen is not None:
            seen.append(context)
        return VisionResult(description="A man opens a door")

    def decide(gap, vis, context="", prev=None):
        return Decision(describe=True, review=False, mode="duck", confidence=1.0, importance=2, tipo="accio")

    texts = iter(["Un home obre la porta.", "Un home obre una finestra."])
    return orch.Steps(vision, decide, lambda v, d, b: next(texts, "Frase."),
                      lambda t, m: stubs.AudioResult(stubs.silent_wav(0.1), 0.1, 1.0, t),
                      factcheck=factcheck, rewrite=rewrite, transcribe_region=region)


GAP = [Gap(20.0, 26.0, SHOT, None, 0, look_from=10.0)]


def test_factcheck_keep_retry_drop_error(tmp_path):
    ok, _ = _run(_steps(factcheck=lambda v, t, c: True), None, tmp_path, GAP)
    assert [r[1] for r in ok] == ["Un home obre la porta."]
    verdicts = iter([False, True])
    retry, _ = _run(_steps(factcheck=lambda v, t, c: next(verdicts), rewrite=lambda v, d, b, bad: "Un home."),
                    None, tmp_path, GAP)
    assert [r[1] for r in retry] == ["Un home."]
    dropped, _ = _run(_steps(factcheck=lambda v, t, c: False, rewrite=lambda v, d, b, bad: "Altre."),
                      None, tmp_path, GAP)
    assert dropped == []

    def boom(v, t, c):
        raise RuntimeError("catdecide")
    kept, _ = _run(_steps(factcheck=boom), None, tmp_path, GAP)
    assert len(kept) == 1


def test_factcheck_skips_literal_text(tmp_path):
    steps = _steps(factcheck=lambda v, t, c: False)
    steps.write = lambda v, d, b: "Apareix el text: Hola."
    res, _ = _run(steps, None, tmp_path, GAP)
    assert len(res) == 1


def test_dialogue_reaches_vision_and_decision(tmp_path):
    seen = []
    res, _ = _run(_steps(region=lambda a, s, e: "bon dia a tothom", seen=seen), [(12.0, 15.0)], tmp_path, GAP)
    assert seen == ["bon dia a tothom"] and res[0][3].dialogue == "bon dia a tothom"
    # segunda ejecución: sale de la caché del tramo
    res2, _ = _run(_steps(region=lambda a, s, e: 1 / 0), [(12.0, 15.0)], tmp_path, GAP)
    assert res2[0][3].dialogue == "bon dia a tothom"


def test_empty_dialogue_path(tmp_path):
    seen = []
    res, _ = _run(_steps(region=lambda a, s, e: 1 / 0, seen=seen), [(12.0, 15.0)], tmp_path / "x", GAP)
    assert seen == [""] and len(res) == 1 and res[0][3].dialogue == ""
