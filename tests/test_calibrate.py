import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import calibrate_gaps as c  # noqa: E402


def seg(start, end, mode="duck", wav=1.0, text="una dona entra a la cuina", imp=2):
    return {"start": start, "end": end, "mode": mode, "wav": wav, "text": text, "importance": imp}


def test_overlap_counts_only_speech_intersection():
    assert c.overlap_seconds(2.0, 3.0, [(0, 3), (4, 10)]) == 2.0


def test_pause_segments_never_overlap():
    assert c.segment_overlap(seg(2, 4, "pause", 3.0), [(0, 10)]) == 0.0


def test_voice_metrics_counts_overlap_and_clipped():
    m = c.voice_metrics([seg(0, 1, wav=2.0), seg(5, 7, wav=1.5)], [(1.5, 3)])
    assert m["overlap_segments"] == 1 and m["clipped"] == 1 and m["overlap_s"] == 0.5


def test_coverage_uses_relevant_shots_union():
    shots = [(0, 5), (5, 10), (10, 15)]
    runs = [{"segments": [seg(1, 2, imp=3)]}, {"segments": [seg(6, 7, imp=2), seg(11, 12, imp=1)]}]
    relevant = c.relevant_shots(runs, shots)
    assert relevant == {0, 1}
    assert c.coverage(relevant, c.described_shots(runs[0]["segments"], shots)) == 0.5


def test_short_flags_under_four_words():
    assert len(c.short_flags([seg(0, 1, text="Una dona."), seg(2, 3)])) == 1


def test_pause_metrics_real_and_forced():
    segs = [seg(0, 1, "pause", 2.0), seg(5, 6, "duck", 1.0)]
    m = c.pause_metrics(segs, 60.0)
    assert m == {"pauses_per_min": 1.0, "added_s": 2.0, "pauses_per_min_forced": 2.0, "added_s_forced": 3.0}


def _run(**kw):
    return {"overlap_segments": 0, "clipped": 0, "short": [], **kw}


def test_recommend_lowest_qualifying_threshold():
    by_t = {2.0: [_run()], 1.5: [_run()], 1.2: [_run(clipped=1)]}
    assert c.recommend(by_t)[0] == 1.5


def test_recommend_keeps_default_when_none_qualifies():
    by_t = {2.0: [_run(clipped=1)], 1.5: [_run(short=[1])]}
    assert c.recommend(by_t)[0] == c.MIN_GAP_SECONDS
