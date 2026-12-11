"""T11: reglas de decisión (sin red)."""

import json
import unittest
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

    def test_undecided_forces_describe_and_review(self):
        d = apply_rules(answers(aporta="false", undecided=("aporta",), undecided_conf=0.5), make_gap(), None)
        self.assertTrue(d.describe)
        self.assertTrue(d.review)
        d = apply_rules(answers(importancia="0", undecided=("tipo",), undecided_conf=0.5),
                        make_gap(duration=1.0), None)
        self.assertTrue(d.describe and d.review)

    def test_undecided_but_confident_counts_as_sure(self):
        d = apply_rules(answers(aporta="false", undecided=("aporta", "tipo"), undecided_conf=0.96),
                        make_gap(), None)
        self.assertFalse(d.review)
        self.assertFalse(d.describe)
        d = apply_rules(answers(importancia="3", pausa="true", undecided=("pausa",), undecided_conf=0.9),
                        make_gap(), None)
        self.assertEqual(d.mode, "pause")

    def test_pause_needs_all_conditions(self):
        self.assertEqual(apply_rules(answers(importancia="3", pausa="true"), make_gap(), None).mode, "pause")
        self.assertEqual(apply_rules(answers(importancia="2", pausa="true"), make_gap(), None).mode, "duck")
        self.assertEqual(apply_rules(answers(importancia="3", pausa="false"), make_gap(), None).mode, "duck")
        undecided = answers(importancia="3", pausa="true", undecided=("pausa",), undecided_conf=0.5)
        self.assertEqual(apply_rules(undecided, make_gap(), None).mode, "duck")

    def test_fields_are_copied(self):
        d = apply_rules(answers(importancia="3", tipo="text", conf=0.77), make_gap(), None)
        self.assertEqual((d.importance, d.tipo, d.confidence), (3, "text", 0.77))

    def test_missing_key_raises(self):
        partial = answers()
        del partial["pausa"]
        with self.assertRaisesRegex(KeyError, "pausa"):
            apply_rules(partial, make_gap(), None)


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
