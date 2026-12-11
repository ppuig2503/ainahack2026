"""Mirada atrás: ventana, instantes de la graella y graella única."""

import subprocess

from PIL import Image

from backend.app.chunks import _gap_from, _gap_to
from backend.app.config import GRID_FRAMES, LOOKBACK_MAX_SECONDS
from backend.app.pipeline import vision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import Shot
from backend.app.pipeline.lookback import add_lookback, build_grid, pick_times

SHOTS = [Shot(0.0, 10.0), Shot(10.0, 30.0), Shot(30.0, 60.0)]


def _gap(start, end, opening=False):
    return Gap(start, end, SHOTS[0], None, 0, opening=opening)


def test_first_gap_looks_back_to_zero():
    out = add_lookback([_gap(8.0, 12.0)], SHOTS)
    assert out[0].look_from == 0.0


def test_cap_and_previous_gap_end():
    out = add_lookback([_gap(5.0, 8.0), _gap(50.0, 55.0), _gap(60.0, 62.0)], SHOTS)
    assert out[0].look_from == 0.0
    assert out[1].look_from == 50.0 - LOOKBACK_MAX_SECONDS
    assert out[2].look_from == 55.0  # el fin del hueco anterior manda sobre el tope


def test_opening_has_no_lookback():
    out = add_lookback([_gap(0.0, 0.5, opening=True), _gap(20.0, 24.0)], SHOTS)
    assert out[0].look_from is None and out[0].look_mids == ()
    assert out[1].look_from == 0.5


def test_mids_are_clipped_to_window():
    out = add_lookback([_gap(40.0, 45.0)], SHOTS)[0]
    assert out.look_from == 20.0
    assert out.look_mids == (25.0, 37.5)  # plano 2 recortado a [20,30], plano 3 a [30,45]


def test_pick_times_shots_then_fill():
    times = pick_times(0.0, 20.0, (5.0, 15.0))
    assert len(times) == GRID_FRAMES and times == sorted(times)
    assert 5.0 in times and 15.0 in times


def test_pick_times_dedupes_and_caps():
    assert pick_times(0.0, 20.0, (5.0, 5.2, 5.3)).count(5.0) == 1
    many = tuple(float(i) for i in range(1, 20))
    assert len(pick_times(0.0, 20.0, many)) == GRID_FRAMES


def test_pick_times_short_window_has_fewer_frames():
    times = pick_times(0.0, 1.0, ())
    assert 1 <= len(times) < GRID_FRAMES
    assert all(b - a > 0.4 for a, b in zip(times, times[1:]))


def test_gap_serialization_keeps_lookback():
    gap = add_lookback([_gap(40.0, 45.0)], SHOTS)[0]
    assert _gap_from(_gap_to(gap)) == gap


def test_grid_is_one_image(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=640x360:rate=10:duration=5", "-pix_fmt", "yuv420p", str(video)],
                   check=True)
    out = build_grid(video, [0.5, 1.5, 2.5, 3.5], tmp_path / "grid.jpg")
    with Image.open(out) as im:
        assert im.size[0] == 3 * 320 and im.size[1] == 2 * 180


def test_prompt_explains_grid():
    prompt = vision.build_prompt(True, look_window=(65.0, 80.0))
    assert "1:05" in prompt and "1:20" in prompt and "grid" in prompt
    assert "previous shot" not in prompt


def test_opening_prompt_leads_with_place():
    assert "LEADS with the PLACE" in vision.build_prompt(False, opening=True)
