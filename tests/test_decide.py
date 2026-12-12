"""T11: reglas de decisión (sin red)."""

import asyncio
import json
import unittest
from pathlib import Path
from unittest import mock

from backend.app.pipeline import decide as decide_mod
from backend.app.pipeline.decide import PrevDescription, apply_rules, build_state, decide
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import Shot
from backend.app.pipeline.vision import VisionResult

SHOT = Shot(0.0, 20.0)


def make_gap(start=20.0, duration=5.0) -> Gap:
    return Gap(start, start + duration, SHOT, None, 0)


def answers(aporta="true", importancia="2", tipo="accio", pausa="false",
            undecided=(), conf=0.9, undecided_conf=None):
    raw = {"aporta": aporta, "importancia": importancia, "tipo": tipo, "pausa": pausa}
    return {k: {"choice": v,
                "confidence": undecided_conf if k in undecided and undecided_conf is not None else conf,
                "decided": k not in undecided}
            for k, v in raw.items()}


class ApplyRulesTests(unittest.TestCase):
    def test_not_informative_is_skipped(self):
        d = apply_rules(answers(aporta="false", importancia="3"), make_gap(), None)
        self.assertFalse(d.describe)
        self.assertFalse(d.review)

    def test_high_importance_is_described(self):
        for level in ("2", "3"):
            d = apply_rules(answers(importancia=level), make_gap(duration=1.0), None)
            self.assertTrue(d.describe)

    def test_low_importance_short_gap_is_skipped(self):
        d = apply_rules(answers(importancia="1"), make_gap(duration=3.0), None)
        self.assertFalse(d.describe)

    def test_low_importance_recent_prev_is_skipped(self):
        prev = PrevDescription(text="x", end=15.0)
        d = apply_rules(answers(importancia="0"), make_gap(start=20.0, duration=6.0), prev)
        self.assertFalse(d.describe)

    def test_low_importance_long_gap_and_far_prev_is_described(self):
        prev = PrevDescription(text="x", end=5.0)
        d = apply_rules(answers(importancia="1"), make_gap(start=20.0, duration=6.0), prev)
        self.assertTrue(d.describe)
        self.assertTrue(apply_rules(answers(importancia="0"), make_gap(duration=6.0), None).describe)

    def test_unsure_aporta_is_not_described_and_reviewed(self):
        d = apply_rules(answers(aporta="true", undecided=("aporta",), undecided_conf=0.5), make_gap(), None)
        self.assertFalse(d.describe)
        self.assertTrue(d.review)

    def test_low_confidence_normal_decision_is_not_described(self):
        d = apply_rules(answers(importancia="3", conf=0.84), make_gap(), None, "Una dona obre la porta")
        self.assertFalse(d.describe)
        self.assertEqual(d.confidence, 0.84)

    def test_high_confidence_decision_is_described(self):
        d = apply_rules(answers(importancia="3", conf=0.85), make_gap(), None, "Una dona obre la porta")
        self.assertTrue(d.describe)
        self.assertFalse(d.review)

    def test_low_confidence_is_logged_with_text_and_time(self):
        with self.assertLogs("descriu.pipeline", level="INFO") as logs:
            apply_rules(answers(importancia="3", conf=0.5), make_gap(start=20.0, duration=5.0), None, "Pluja")
        self.assertIn("Pluja", logs.output[0])
        self.assertIn("20.00-25.00", logs.output[0])

    def test_undecided_others_do_not_review(self):
        for key in ("importancia", "tipo", "pausa"):
            d = apply_rules(answers(undecided=(key,), undecided_conf=0.5), make_gap(), None)
            self.assertFalse(d.review, key)

    def test_undecided_but_confident_counts_as_sure(self):
        d = apply_rules(answers(aporta="false", undecided=("aporta",), undecided_conf=0.96),
                        make_gap(), None)
        self.assertFalse(d.review)
        self.assertFalse(d.describe)

    def test_pause_threshold_and_conditions(self):
        def mode(importancia="3", pausa="true", conf=0.65):
            a = answers(importancia=importancia, pausa=pausa, undecided=("pausa",), undecided_conf=conf)
            return apply_rules(a, make_gap(), None).mode
        self.assertEqual(mode(conf=0.65), "pause")
        self.assertEqual(mode(conf=0.55), "duck")
        self.assertEqual(mode(importancia="2"), "duck")
        self.assertEqual(mode(pausa="false"), "duck")
        self.assertEqual(apply_rules(answers(importancia="3", pausa="true"), make_gap(), None).mode, "pause")

    def test_fields_are_copied(self):
        d = apply_rules(answers(importancia="3", tipo="text", conf=0.77), make_gap(), None)
        self.assertEqual((d.importance, d.tipo, d.confidence), (3, "text", 0.77))

    def test_missing_key_raises(self):
        partial = answers()
        del partial["pausa"]
        with self.assertRaisesRegex(KeyError, "pausa"):
            apply_rules(partial, make_gap(), None)


class ExemptFromConfidenceTests(unittest.TestCase):
    def test_key_moment_is_said_without_catdecide(self):
        from backend.app.pipeline.event_engine import key_decision
        self.assertTrue(key_decision().describe)

    def test_opening_is_said_even_with_low_confidence_answers(self):
        from backend.app.pipeline import orchestrator as orch
        from backend.app.pipeline import stubs
        from backend.app.pipeline.opening import add_opening
        from backend.app.pipeline.ingest import IngestResult
        ing = IngestResult("fake", Path("fake.mp4"), Path("a.wav"), 30.0, [Shot(0.0, 30.0)])
        gap = add_opening([], ing)[0]
        steps = orch.offline_steps()
        steps.decide = lambda *a: apply_rules(answers(importancia="0", conf=0.2), gap, None)
        dec = asyncio.run(orch._decide(steps, gap, stubs.vision_stub(gap), "", None, {}, [False], 0))
        self.assertTrue(dec.describe)

    def test_high_confidence_normal_gap_is_described_via_decide(self):
        from backend.app.pipeline import orchestrator as orch
        from backend.app.pipeline import stubs
        steps = orch.offline_steps()
        steps.decide = lambda gap, vis, ctx, prev: apply_rules(answers(importancia="3", conf=0.9), gap, prev)
        dec = asyncio.run(orch._decide(steps, make_gap(), stubs.vision_stub(make_gap()), "", None, {}, [False], 0))
        self.assertTrue(dec.describe)


class StateAndDecideTests(unittest.TestCase):
    def test_build_state(self):
        vision = VisionResult(description="Una dona obre la porta", on_screen_text="Barcelona")
        state = json.loads(build_state(make_gap(duration=4.5), vision, "hola", PrevDescription(text="abans", end=1.0)))
        self.assertEqual(state["durada_hueco"], 4.5)
        self.assertEqual(state["descripcio_anterior"], "abans")
        self.assertEqual(state["dialeg"], "hola")
        self.assertIn("Barcelona", state["text_en_pantalla"])

    def test_decide_calls_aina(self):
        vision = VisionResult(description="x")
        with mock.patch.object(decide_mod.aina, "decide", return_value=answers()) as fake:
            d = decide(make_gap(), vision)
        self.assertTrue(d.describe)
        self.assertEqual(fake.call_args.args[1], decide_mod.QUESTIONS)


if __name__ == "__main__":
    unittest.main()
