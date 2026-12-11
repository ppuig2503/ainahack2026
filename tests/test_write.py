"""T12: redacción de la audiodescripción (sin red)."""

import unittest
from unittest import mock

from backend.app.config import PAUSE_MAX_WORDS, WORDS_PER_SECOND
from backend.app.pipeline import write as write_mod
from backend.app.pipeline.decide import Decision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import Shot
from backend.app.pipeline.vision import VisionResult

SHOT = Shot(0.0, 20.0)


def make_gap(duration=5.0) -> Gap:
    return Gap(20.0, 20.0 + duration, SHOT, None, 0)


def make_decision(tipo="accio", mode="duck") -> Decision:
    return Decision(describe=True, review=False, mode=mode,
                    confidence=0.9, importance=2, tipo=tipo)


class BudgetTests(unittest.TestCase):
    def test_duck_uses_words_per_second(self):
        self.assertEqual(write_mod.budget_words(make_gap(5.0), "duck"), int(WORDS_PER_SECOND * 5.0))

    def test_pause_uses_fixed_budget(self):
        self.assertEqual(write_mod.budget_words(make_gap(2.0), "pause"), PAUSE_MAX_WORDS)

    def test_tiny_gap_gives_at_least_one_word(self):
        self.assertEqual(write_mod.budget_words(make_gap(0.1), "duck"), 1)


class CleanTests(unittest.TestCase):
    def test_strips_quotes_and_adds_period(self):
        self.assertEqual(write_mod.clean('  «Un home entra»  '), "Un home entra.")

    def test_takes_first_non_empty_line(self):
        self.assertEqual(write_mod.clean('\n\n"Una dona seu."\nNota extra'), "Una dona seu.")

    def test_keeps_existing_period(self):
        self.assertEqual(write_mod.clean("Plou."), "Plou.")

    def test_empty_stays_empty(self):
        self.assertEqual(write_mod.clean("  \n "), "")


class PromptTests(unittest.TestCase):
    def test_text_type_includes_literal_text(self):
        vision = VisionResult(description="A sign", on_screen_text="Merli S.A.")
        messages = write_mod.build_prompt(vision, make_decision("text"), 10)
        self.assertIn("Merli S.A.", messages[-1]["content"])

    def test_other_types_omit_on_screen_text(self):
        vision = VisionResult(description="A man walks", on_screen_text="Merli S.A.")
        messages = write_mod.build_prompt(vision, make_decision("accio"), 10)
        self.assertNotIn("Merli S.A.", messages[-1]["content"])
        self.assertIn("A man walks", messages[-1]["content"])


class WriteTests(unittest.TestCase):
    vision = VisionResult(description="A man walks")

    def test_within_budget_does_not_shorten(self):
        with mock.patch.object(write_mod.aina, "chat", return_value="Un home camina") as chat:
            out = write_mod.write(self.vision, make_decision(), 5)
        self.assertEqual(out, "Un home camina.")
        self.assertEqual(chat.call_count, 1)

    def test_over_budget_shortens_once(self):
        replies = ["Un home gran camina lentament pel carrer", "Un home camina."]
        with mock.patch.object(write_mod.aina, "chat", side_effect=replies) as chat:
            out = write_mod.write(self.vision, make_decision(), 3)
        self.assertEqual(out, "Un home camina.")
        self.assertEqual(chat.call_count, 2)

    def test_residual_overflow_is_not_looped(self):
        replies = ["Un home gran camina lentament", "Un home gran camina lentament pel carrer"]
        with mock.patch.object(write_mod.aina, "chat", side_effect=replies) as chat:
            write_mod.write(self.vision, make_decision(), 2)
        self.assertEqual(chat.call_count, 2)


if __name__ == "__main__":
    unittest.main()
