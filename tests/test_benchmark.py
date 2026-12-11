from scripts import benchmark as b

TIMINGS = {
    "total": 40.0,
    "steps": {"ingest": 1.0, "gaps": 0.5, "transcribe": 3.0, "vision": 10.0,
              "decide": 6.0, "write": 2.0, "speak": 4.0},
    "gaps": [{"start": 0, "end": 3, "vision": 4.0, "decide": 2.0, "write": 1.0, "speak": 1.5},
             {"start": 5, "end": 9, "vision": 6.0, "decide": 4.0, "write": 1.0, "speak": 2.5}],
    "n_gaps": 2, "n_segments": 2,
}
RESULT = {"wall": 40.0, "cache_s": 0.02, "timings": TIMINGS, "segments": []}


def test_step_rows_sum_and_max():
    rows = {r[0]: r for r in b.step_rows(TIMINGS)}
    assert rows["vision"] == ("vision", 10.0, 6.0)
    assert rows["ingest"] == ("ingest", 1.0, None)


def test_slowest_step_and_verdict():
    assert b.slowest_step(TIMINGS) == "vision"
    assert b.verdict(40, 0.02)
    assert not b.verdict(100, 0.02)
    assert not b.verdict(40, 1.5)


def test_markdown_contains_table_and_marks():
    md = b.video_markdown("merli", RESULT)
    assert "| vision | 10.00 | 6.00 |" in md
    assert "Huecos: 2; segmentos: 2" in md
    assert "✅" in md and "❌" not in md


def test_advice_only_when_over_limit():
    assert b.advice(TIMINGS, 40, 4) == ""
    assert "MAX_CONCURRENCY actual 4" in b.advice(TIMINGS, 120, 4)


def test_replace_section_is_idempotent():
    doc = "# T\n\n## A\n\nuno\n\n## Pipeline completo (T16)\n\nviejo\n\n## B\n\ndos\n"
    sec1 = b.section_markdown({"merli": RESULT}, "2026-12-11", 4)
    once = b.replace_section(doc, sec1)
    assert "viejo" not in once and "## B\n\ndos" in once
    assert b.replace_section(once, sec1) == once
    appended = b.replace_section("# T\n\n## A\n\nuno\n", sec1)
    assert appended.count(b.SECTION_TITLE) == 1
    assert b.replace_section(appended, sec1) == appended
