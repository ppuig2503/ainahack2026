"""T10: texto en pantalla destacado (sin red)."""

import json
import unittest
from unittest import mock

from backend.app.pipeline import vision
from backend.app.pipeline.gaps import Gap
from backend.app.pipeline.ingest import Shot


class PromptTests(unittest.TestCase):
    def test_prompt_only_prominent_text(self):
        prompt = vision.build_prompt(False)
        self.assertIn("ONLY prominent text", prompt)
        self.assertIn("ignore background writing", prompt)


class CleanTests(unittest.TestCase):
    def test_collapses_whitespace(self):
        self.assertEqual(vision.clean_on_screen_text("  PA  NEGRE "), "PA NEGRE")

    def test_drops_fragments(self):
        self.assertEqual(vision.clean_on_screen_text("Sò"), "")

    def test_empty(self):
        self.assertEqual(vision.clean_on_screen_text(""), "")


class DescribeTests(unittest.TestCase):
    def test_describe_applies_cleaning(self):
        gap = Gap(20.0, 25.0, Shot(0.0, 20.0), None, 0)
        raw = json.dumps({"description": "Una aula.", "on_screen_text": " Sò "})
        with mock.patch.object(vision, "describe_images", return_value=raw):
            result = vision.describe(gap, [])
        self.assertEqual(result.description, "Una aula.")
        self.assertEqual(result.on_screen_text, "")


if __name__ == "__main__":
    unittest.main()
