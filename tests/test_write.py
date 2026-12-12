"""T12: redacción de la audiodescripción (sin red)."""

import unittest
from unittest import mock

from backend.app.config import (
    PAUSE_MAX_WORDS,
    WORDS_PER_SECOND,
    WRITE_MAX_SHORTEN_TRIES,
    WRITE_WORD_MARGIN,
)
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
    def test_other_types_omit_on_screen_text(self):
        vision = VisionResult(description="A man walks", on_screen_text="Merli S.A.")
        messages = write_mod.build_prompt(vision, make_decision("accio"), 10)
        self.assertNotIn("Merli S.A.", messages[-1]["content"])
        self.assertIn("A man walks", messages[-1]["content"])


    def test_prompt_has_margin_target_and_hard_max(self):
        vision = VisionResult(description="A man walks")
        content = write_mod.build_prompt(vision, make_decision(), 10)[-1]["content"]
        self.assertIn(f"unes {10 - WRITE_WORD_MARGIN} paraules", content)
        self.assertIn("màxim absolut és 10", content)

    def test_prompt_has_only_facts_rule(self):
        vision = VisionResult(description="A man walks")
        messages = write_mod.build_prompt(vision, make_decision(), 10)
        self.assertIn("NOMÉS fets", messages[0]["content"])
        self.assertIn("ometeix", messages[0]["content"])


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

    def test_shorten_retried_up_to_limit(self):
        long = "Un home gran camina lentament pel carrer"
        with mock.patch.object(write_mod.aina, "chat", return_value=long) as chat:
            out = write_mod.write(self.vision, make_decision(), 2)
        self.assertEqual(chat.call_count, 1 + WRITE_MAX_SHORTEN_TRIES)
        self.assertEqual(out, long + ".")

    def test_shorten_stops_once_within_budget(self):
        replies = ["Un home gran camina lentament pel carrer",
                   "Un home gran camina lentament", "Un home camina", "no usat"]
        with mock.patch.object(write_mod.aina, "chat", side_effect=replies) as chat:
            out = write_mod.write(self.vision, make_decision(), 3)
        self.assertEqual(out, "Un home camina.")
        self.assertEqual(chat.call_count, 3)

    def test_literal_text_skips_aina_and_keeps_verbatim(self):
        vision = VisionResult(description="A sign", on_screen_text="  Merli  S.A.\nOberta  24h ")
        with mock.patch.object(write_mod.aina, "chat") as chat:
            out = write_mod.write(vision, make_decision("text"), 3)
        chat.assert_not_called()
        self.assertEqual(out, "Apareix el text: Merli S.A. Oberta 24h.")

    def test_other_type_with_text_description_uses_literal(self):
        vision = VisionResult(description="Golden text appears against a dark background",
                              on_screen_text="basat en el best seller PA NEGRE")
        with mock.patch.object(write_mod.aina, "chat") as chat:
            out = write_mod.write(vision, make_decision("accio"), 5)
        chat.assert_not_called()
        self.assertEqual(out, "Apareix el text: basat en el best seller PA NEGRE.")

    def test_other_type_without_text_keywords_uses_aina(self):
        vision = VisionResult(description="A man walks down the street",
                              on_screen_text="PA NEGRE")
        with mock.patch.object(write_mod.aina, "chat", return_value="Un home camina.") as chat:
            out = write_mod.write(vision, make_decision("accio"), 5)
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(out, "Un home camina.")

    def test_text_type_without_text_uses_aina(self):
        vision = VisionResult(description="A sign", on_screen_text="  ")
        with mock.patch.object(write_mod.aina, "chat", return_value="Un cartell.") as chat:
            write_mod.write(vision, make_decision("text"), 5)
        self.assertEqual(chat.call_count, 1)

    def test_fallback_keeps_whole_sentences_after_retries(self):
        long = "Un home camina. Una dona seu al banc i mira els cotxes."
        with mock.patch.object(write_mod.aina, "chat", return_value=long):
            out = write_mod.write(self.vision, make_decision(), 4)
        self.assertEqual(out, "Un home camina.")

    def test_shorten_prompt_has_count_and_max(self):
        with mock.patch.object(write_mod.aina, "chat", return_value="Un home.") as chat:
            write_mod.shorten("Un home gran camina.", 3)
        content = chat.call_args[0][0][-1]["content"]
        self.assertIn("4 paraules", content)
        self.assertIn("exactament 3", content)


class OpeningFallbackTests(unittest.TestCase):
    VISION = VisionResult(description="In a classroom, a man stands before students. He speaks.")

    def _opening(self, replies):
        dec = Decision(describe=True, importance=3, review=False, confidence=1.0,
                       tipo="escena", mode="duck", opening=True)
        with mock.patch.object(write_mod.aina, "chat", side_effect=replies) as chat:
            return write_mod.write(self.VISION, dec, 15), chat.call_count

    def test_short_opening_retries_once(self):
        text, calls = self._opening(["Una aula d'institut.",
                                     "Una aula d'institut. Un professor parla als alumnes."])
        self.assertEqual(calls, 2)
        self.assertEqual(text, "Una aula d'institut. Un professor parla als alumnes.")

    def test_still_short_falls_back_to_vision(self):
        text, calls = self._opening(["Una aula d'institut.", "Una aula d'institut.",
                                     "En una aula, un home és davant dels alumnes."])
        self.assertEqual(calls, 3)
        self.assertEqual(text, "Una aula d'institut. En una aula, un home és davant dels alumnes.")


class FirstSentencesTests(unittest.TestCase):
    def test_longest_prefix_that_fits(self):
        text = "Un home entra. Seu a taula. Beu cafè amb calma."
        self.assertEqual(write_mod.first_sentences_within(text, 6), "Un home entra. Seu a taula.")

    def test_first_sentence_only(self):
        self.assertEqual(write_mod.first_sentences_within("Un home entra. Seu a taula.", 3),
                         "Un home entra.")

    def test_none_when_first_does_not_fit(self):
        self.assertIsNone(write_mod.first_sentences_within("Un home gran entra. Seu.", 2))

    def test_none_for_single_sentence(self):
        self.assertIsNone(write_mod.first_sentences_within("Un home entra", 5))


class TextWithoutContentTests(unittest.TestCase):
    def test_positive_when_text_mentioned_and_empty(self):
        v = VisionResult(description="Gold text appears on a dark background", on_screen_text="")
        self.assertTrue(write_mod.mentions_text_without_content(v))

    def test_case_insensitive(self):
        v = VisionResult(description="Opening CREDITS roll", on_screen_text="")
        self.assertTrue(write_mod.mentions_text_without_content(v))

    def test_negative_when_on_screen_text_present(self):
        v = VisionResult(description="Gold text appears", on_screen_text="PA NEGRE")
        self.assertFalse(write_mod.mentions_text_without_content(v))

    def test_word_boundary_context_is_not_text(self):
        v = VisionResult(description="A man walks in a rural context", on_screen_text="")
        self.assertFalse(write_mod.mentions_text_without_content(v))

    def test_write_returns_empty_without_calling_aina(self):
        v = VisionResult(description="Gold text appears on a dark background", on_screen_text="")
        with mock.patch.object(write_mod.aina, "chat") as chat:
            self.assertEqual(write_mod.write(v, make_decision(), 8), "")
        chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class OpeningFitTests(unittest.TestCase):
    LONG = ("Un home amb jaqueta blava clara i camisa amb collarets fa un gest cap endavant mentre parla. "
            "Un home amb una armilla blava clara i camisa amb collarets fa un gest cap endavant mentre parla.")

    def test_dedupe_drops_near_identical_sentences(self):
        out = write_mod.dedupe_sentences(self.LONG)
        self.assertEqual(len(write_mod.split_sentences(out)), 1)

    def test_fit_opening_respects_budget(self):
        text = "Una cuina. " + self.LONG
        with mock.patch.object(write_mod, "shorten", side_effect=lambda t, b: t):
            out = write_mod.fit_opening(text, ["l'home de la camisa grisa"], 15)
        self.assertLessEqual(write_mod.count_words(out), 15)
        self.assertTrue(out.startswith("Una cuina."))

    def test_fit_opening_fallback_place_plus_cast(self):
        text = "Una cuina ampla amb molta llum. Un home amb jaqueta blava clara i camisa amb collarets parla molt."
        with mock.patch.object(write_mod, "shorten", side_effect=lambda t, b: t):
            out = write_mod.fit_opening(text, ["l'home de la camisa grisa"], 13)
        self.assertEqual(out, "Una cuina ampla amb molta llum. L'home de la camisa grisa.")


class CastLabelTests(unittest.TestCase):
    CAST = ["l'home de la camisa grisa"]

    def setUp(self):
        patcher = mock.patch.object(write_mod.config, "KEY_PATH", "full")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_replaces_generic_man_mid_and_start(self):
        self.assertEqual(write_mod.apply_cast_labels("Un home obre la porta.", self.CAST),
                         "L'home de la camisa grisa obre la porta.")
        self.assertEqual(write_mod.apply_cast_labels("A la cuina, un home seu.", self.CAST),
                         "A la cuina, l'home de la camisa grisa seu.")

    def test_ambiguous_or_other_gender_untouched(self):
        two = self.CAST + ["l'home de la jaqueta blava"]
        self.assertEqual(write_mod.apply_cast_labels("Un home seu.", two), "Un home seu.")
        self.assertEqual(write_mod.apply_cast_labels("Una dona seu.", self.CAST), "Una dona seu.")
        self.assertEqual(write_mod.apply_cast_labels("Un altre home seu.", self.CAST), "Un altre home seu.")

    def test_prompt_puts_cast_first(self):
        vis = VisionResult(description="A man sits")
        dec = make_decision().model_copy(update={"cast": self.CAST})
        user = write_mod.build_prompt(vis, dec, 10)[-1]["content"]
        self.assertTrue(user.startswith("Personatges"))
        self.assertIn("Exemple", user)

    def test_generic_followed_by_description_untouched(self):
        self.assertEqual(write_mod.apply_cast_labels("Un home amb jaqueta verda seu.", self.CAST),
                         "Un home amb jaqueta verda seu.")

    def test_bare_definite_replaced_when_unique(self):
        self.assertEqual(write_mod.apply_cast_labels("L'home agafa dues espelmes.", self.CAST),
                         "L'home de la camisa grisa agafa dues espelmes.")

    def test_two_bare_occurrences_become_indefinite(self):
        out = write_mod.apply_cast_labels("L'home surt i l'home entra amb camisa.", self.CAST)
        self.assertEqual(out, "Un home surt i un altre home entra amb camisa.")

    def test_two_male_labels_make_bare_indefinite(self):
        two = self.CAST + ["l'home de la jaqueta blava"]
        self.assertEqual(write_mod.apply_cast_labels("L'home surt.", two), "Un home surt.")

    def test_existing_label_is_kept(self):
        self.assertEqual(write_mod.apply_cast_labels("L'home de la camisa grisa surt.", self.CAST),
                         "L'home de la camisa grisa surt.")
