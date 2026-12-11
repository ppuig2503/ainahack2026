"""Pruebas de los contratos de los clientes, sin acceso a las APIs."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from backend.app.clients import aina, gemini


class ModelClientTests(unittest.TestCase):
    def test_chat_uses_fast_mode(self):
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [
            SimpleNamespace(message=SimpleNamespace(content="Hola"))
        ]
        with patch.object(aina, "get_client", return_value=client):
            self.assertEqual(aina.chat([{"role": "user", "content": "Hola"}]), "Hola")
        self.assertEqual(client.chat.completions.create.call_args.kwargs["extra_body"],
                         {"chat_template_kwargs": {"enable_thinking": False}})

    def test_decide_uses_systemone_and_returns_answers(self):
        session = MagicMock()
        response = session.__enter__.return_value.post.return_value
        answers = {
            "q": {"choice": "true", "confidence": 0.9, "decided": False,
                  "probabilities": {"true": 0.9, "false": 0.1}},
            "score": {"choice": "2", "confidence": 0.39, "decided": False,
                      "within_one": 0.863, "probabilities": {"0": 0.137, "1": 0.25, "2": 0.39, "3": 0.224}},
        }
        response.json.return_value = {"answers": answers}
        questions = {"q": {"type": "noul", "instructions": "Sí?"}}
        with patch.object(aina.requests, "Session", return_value=session), patch.object(aina, "auth_headers", return_value={}):
            result = aina.decide("estat", questions)
        args, kwargs = session.__enter__.return_value.post.call_args
        self.assertTrue(args[0].endswith("/systemone"))
        self.assertEqual(kwargs["json"]["questions"], questions)
        self.assertNotIn("temperature", kwargs["json"])
        self.assertEqual(result, answers)
        response.raise_for_status.assert_called_once()

    def test_decide_falls_back_to_calibrated_chat_on_404(self):
        session = MagicMock()
        session.__enter__.return_value.post.return_value.status_code = 404
        client = MagicMock()
        answer = {"choice": "true", "confidence": 0.9, "decided": False,
                  "probabilities": {"true": 0.9, "false": 0.1}}
        payload = {"provider": "catdecide", "spec": "ca-codes-v1", "answers": {"q": answer}}
        client.chat.completions.create.return_value.choices = [
            SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))
        ]
        questions = {"q": {"type": "noul", "instructions": "Sí?"}}
        with patch.object(aina.requests, "Session", return_value=session), \
             patch.object(aina, "auth_headers", return_value={}), \
             patch.object(aina, "get_client", return_value=client):
            self.assertEqual(aina.decide("estat", questions), {"q": answer})
            request = json.loads(client.chat.completions.create.call_args.kwargs["messages"][0]["content"])
            self.assertEqual(request["questions"], questions)
            payload["spec"] = "unknown"
            client.chat.completions.create.return_value.choices[0].message.content = json.dumps(payload)
            with self.assertRaises(ValueError):
                aina.decide("estat", questions)

    def test_audio_clients_and_voice_validation(self):
        client = MagicMock()
        client.audio.speech.create.return_value.content = b"audio"
        client.audio.transcriptions.create.return_value.text = "Bon dia"
        with TemporaryDirectory() as directory, patch.object(aina, "get_client", return_value=client):
            path = Path(directory) / "audio.wav"
            path.write_bytes(b"audio")
            self.assertEqual(aina.tts("Bon dia", voice="2"), b"audio")
            self.assertEqual(aina.transcribe(path), "Bon dia")
            self.assertNotIn("response_format", client.audio.transcriptions.create.call_args.kwargs)
            with self.assertRaises(ValueError):
                aina.tts("Bon dia", voice="8")

    def test_gemini_sends_image_and_schema(self):
        buffer = BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, format="PNG")
        client = MagicMock()
        client.models.generate_content.return_value.text = '{"description":"ok"}'
        schema = {"type": "object", "properties": {"description": {"type": "string"}}}
        with patch.object(gemini, "get_client", return_value=client):
            result = gemini.describe_images([buffer.getvalue()], "Describe", response_schema=schema)
        self.assertIn("description", result)
        call = client.models.generate_content.call_args.kwargs
        self.assertEqual(call["contents"][1].inline_data.mime_type, "image/png")
        self.assertEqual(call["config"].response_mime_type, "application/json")
        with self.assertRaises(ValueError):
            gemini.describe_images([], "Describe")


if __name__ == "__main__":
    unittest.main()
