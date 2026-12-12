"""Frases fijas de la extensión (sin red)."""

import json
from pathlib import Path
import unittest

from scripts import make_extension_prompts as prompts

EXTENSION = Path(__file__).resolve().parent.parent / "extension"


class ExtensionPromptsTest(unittest.TestCase):
    def test_phrases_match_extension_locale(self):
        messages = json.loads((EXTENSION / "_locales/ca/messages.json").read_text(encoding="utf-8"))
        for name in ("on", "off"):
            self.assertEqual(prompts.PHRASES[name], messages[name]["message"])

    def test_output_paths_live_in_extension_audio_and_exist(self):
        for name in prompts.PHRASES:
            path = prompts.output_path(name)
            self.assertEqual(path.parent, EXTENSION / "audio")
            self.assertTrue(path.is_file() and path.stat().st_size > 1000, name)


if __name__ == "__main__":
    unittest.main()
