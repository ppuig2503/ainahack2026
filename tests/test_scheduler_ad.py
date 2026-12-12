"""Planificador de dos listas (puro): prioridad, caducidad, combinación y pausas forzadas."""

from backend.app.pipeline.events import Event
from backend.app.pipeline.scheduler_ad import Slot, schedule


def ev(t, imp, desc=None, scene=False):
    return Event(t, desc or f"e{t}", importance=imp, scene_start=scene)


def names(plan):
    return [(a.slot.start, [e.description for e in a.events]) for a in plan.assignments]


def test_highest_importance_wins_even_if_older():
    plan = schedule([ev(1, 3, "a"), ev(5, 2, "b")], [Slot(6, 9)])
    assert names(plan) == [(6, ["a"])]


def test_tie_goes_to_most_recent():
    plan = schedule([ev(1, 2, "old"), ev(5, 2, "new")], [Slot(6, 8)])  # 2 s: sin presupuesto para unir
    assert names(plan) == [(6, ["new"])]


def test_event_after_slot_end_is_not_a_candidate():
    assert schedule([ev(10, 3)], [Slot(2, 6)]).assignments == []


def test_expired_event_is_not_said():
    plan = schedule([ev(1, 2)], [Slot(27, 31)])  # 27 - 1 > 25
    assert plan.assignments == []
    plan = schedule([ev(2, 2)], [Slot(27, 31)])
    assert len(plan.assignments) == 1


def test_importance_zero_never_and_one_only_in_long_slots():
    assert schedule([ev(1, 0)], [Slot(2, 12)]).assignments == []
    assert schedule([ev(1, 1)], [Slot(2, 5.5)]).assignments == []  # 3,5 s < 4 s
    assert len(schedule([ev(1, 1)], [Slot(2, 6)]).assignments) == 1


def test_said_event_is_not_repeated_in_next_slot():
    plan = schedule([ev(1, 2)], [Slot(2, 5), Slot(8, 11)])
    assert names(plan) == [(2, ["e1"])]


def test_each_slot_takes_the_best_remaining():
    plan = schedule([ev(1, 3, "a"), ev(3, 2, "b")], [Slot(4, 7), Slot(9, 12)])
    assert names(plan) == [(4, ["a"]), (9, ["b"])]


def test_combines_two_important_events_when_budget_allows(full_path):
    plan = schedule([ev(1, 2, "a"), ev(3, 3, "b")], [Slot(4, 10)])  # 6 s ~ 16 palabras
    assert names(plan) == [(4, ["a", "b"])]  # cronológico


def test_no_combination_with_short_budget_or_low_importance():
    assert names(schedule([ev(1, 2, "a"), ev(3, 3, "b")], [Slot(4, 8)])) == [(4, ["b"])]
    assert names(schedule([ev(1, 1, "a"), ev(3, 3, "b")], [Slot(4, 12)])) == [(4, ["b"])]


def test_scene_change_announced_drops_older_events():
    events = [ev(1, 2, "old"), ev(10, 3, "new", scene=True)]
    plan = schedule(events, [Slot(11, 15), Slot(20, 24)])
    assert names(plan) == [(11, ["new"])]  # "old" es de la escena anterior: no se dice después


def test_scene_change_not_yet_announced_does_not_cut():
    events = [ev(1, 3, "old"), ev(10, 1, "new", scene=True)]
    plan = schedule(events, [Slot(3, 6)])
    assert names(plan) == [(3, ["old"])]


SPEECH = [(0.0, 4.0), (30.0, 34.0), (40.0, 50.0)]


def test_unsaid_importance_three_forces_pause_at_end_of_next_speech():
    plan = schedule([ev(31, 3, "key")], [], SPEECH)
    (a,) = plan.assignments
    assert a.slot.pause and a.slot.start == 34.0 and [e.description for e in a.events] == ["key"]


def test_forced_pause_uses_next_region_when_event_is_in_silence():
    (a,) = schedule([ev(36, 3)], [], SPEECH).assignments
    assert a.slot.start == 50.0


def test_pause_respects_interval_and_last_pause():
    assert schedule([ev(31, 3)], [], SPEECH, last_pause_end=10.0).assignments == []  # 34 - 10 < 45
    assert len(schedule([ev(31, 3)], [], SPEECH, last_pause_end=-20.0).assignments) == 1
    plan = schedule([ev(31, 3, "a"), ev(41, 3, "b")], [], SPEECH)
    assert [e.description for a in plan.assignments for e in a.events] == ["a"]  # la 2.ª, < 45 s después


def test_pause_not_forced_when_it_would_come_too_late():
    assert schedule([ev(1, 3)], [], [(60.0, 70.0)]).assignments == []  # 70 - 1 > 25


def test_pause_not_forced_for_lower_importance_or_without_speech():
    assert schedule([ev(31, 2)], [], SPEECH).assignments == []
    assert schedule([ev(31, 3)], [], None).assignments == []


def test_pause_does_not_clash_with_slot_starting_there():
    plan = schedule([ev(31, 3, "a"), ev(32, 3, "b")], [Slot(34, 36)], SPEECH)
    assert names(plan) == [(34, ["b"])]  # "a" no puede pausar en 34: ya empieza otro segmento


def test_carry_keeps_live_events_instead_of_forcing_or_expiring():
    plan = schedule([ev(28, 3, "key"), ev(29, 2, "mid"), ev(2, 2, "old")], [], SPEECH, span_end=30.0, carry=True)
    assert {e.description for e in plan.pending} == {"key", "mid"}  # "old" ya caducó
    assert plan.assignments == []
    plan = schedule([ev(28, 3, "key")], [], SPEECH, span_end=30.0)  # sin carry: pausa forzada
    assert len(plan.assignments) == 1 and plan.pending == []


def test_pending_event_is_said_in_next_chunk():
    first = schedule([ev(28, 2, "late")], [], SPEECH, span_end=30.0, carry=True)
    again = schedule(first.pending, [Slot(32, 36)], span_end=60.0, carry=True)
    assert names(again) == [(32, ["late"])] and again.pending == []
