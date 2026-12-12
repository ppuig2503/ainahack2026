"""Motor v4 «avanzado» (ENGINE_V4): cada test enciende v4 con el fixture `v4`."""

from __future__ import annotations

import pytest

from backend.app import config
from backend.app.pipeline.gaps import gaps_from_speech
from backend.app.pipeline.ingest import Shot

SHOTS = [Shot(0.0, 3.0), Shot(3.0, 8.0), Shot(8.0, 9.0), Shot(9.0, 12.0)]


def spans(gaps):
    return [(g.start, g.end) for g in gaps]


# --- 1. entrada tras el diálogo y margen de cola -------------------------------------------

def test_gaps_lead_in_and_tail(v4):
    gaps = gaps_from_speech([(0.5, 2.0), (6.5, 9.5)], SHOTS, 12.0, min_gap=2.0)
    # el primero (tras voz, a 2,0 s) entra 0,3 s tarde y acaba 0,1 s antes; el último acaba con el vídeo: sin cola
    assert spans(gaps) == [(2.3, 6.4), (9.8, 12.0)]


def test_gaps_margins_never_below_min_effective(v4):
    gaps = gaps_from_speech([(0.0, 2.0), (3.2, 9.0)], SHOTS, 12.0, min_gap=1.2)
    # 1,2 s brutos: entrada min(0,3, 0,2/2) = 0,1; cola min(0,1, 0,1/2) = 0,05 -> 1,05 s >= 1,0
    assert spans(gaps)[0] == (2.1, 3.15)
    short = gaps_from_speech([(0.0, 2.0), (2.9, 9.0)], SHOTS, 12.0, min_gap=0.5)
    assert spans(short)[0] == (2.0, 2.9)  # ya era menor que AD_MIN_EFFECTIVE_SECONDS: intacto


def test_gaps_min_gap_on_raw_duration(v4):
    gaps = gaps_from_speech([(0.0, 2.0), (3.2, 9.0)], SHOTS, 12.0)  # min_gap por defecto: 1,2 s con v4
    assert len(gaps) == 2 and gaps[0].duration < 1.2


def test_gaps_start_of_video_untouched(v4):
    gaps = gaps_from_speech([(4.0, 6.0)], SHOTS, 12.0, min_gap=2.0)
    assert spans(gaps)[0] == (0.0, 4.0)  # empieza en t=0 sin voz antes: la apertura no cambia
    gaps = gaps_from_speech([(0.0, 0.5), (4.0, 6.0)], SHOTS, 12.0, min_gap=2.0)
    assert spans(gaps)[0] == (0.5, 4.0)  # antes de OPENING_MERGE_SECONDS: será la apertura, sin márgenes


def test_gaps_v3_unchanged():
    assert not config.ENGINE_V4
    gaps = gaps_from_speech([(0.5, 2.0), (6.5, 9.5)], SHOTS, 12.0)
    assert spans(gaps) == [(2.0, 6.5), (9.5, 12.0)]


def test_min_gap_and_version(v4):
    from backend.app.pipeline.orchestrator import pipeline_version
    assert config.min_gap() == 1.2 and pipeline_version() == 13


def test_min_gap_and_version_v3():
    from backend.app.pipeline.orchestrator import pipeline_version
    assert config.min_gap() == 2.0 and pipeline_version() == 12
