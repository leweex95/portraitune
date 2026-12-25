import base64
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from portraitune.config import Settings
from portraitune.images import inspect_image
from portraitune.providers import capabilities_for
from portraitune.providers.base import UnsupportedCapability
from portraitune.providers.gemini import GeminiProvider
from portraitune.providers.http import ProviderError
from portraitune.providers.openai import OpenAIProvider
from tests.helpers import image_bytes


class ProviderAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(
            data_dir=Path(self.temp.name), openai_api_key="test-openai-key",
            gemini_api_key="test-gemini-key", timeout_seconds=2, max_retries=2,
        )
        self.image = image_bytes()
        _, self.media_type, _ = inspect_image(self.image)

    def transport(self, handler):
        return httpx.MockTransport(handler)

    def test_openai_responses_vision_uses_exact_model_and_inline_image(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers["Authorization"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={
                "id": "resp-fixture", "model": "served-openai-model",
                "output_text": "Fixture description",
                "usage": {"input_tokens": 12, "output_tokens": 4},
            })

        adapter = OpenAIProvider(self.settings, self.transport(handler))
        result = adapter.analyze("requested-model", "describe", self.image, self.media_type)
        body = seen["body"]
        self.assertEqual(seen["url"], "https://api.openai.com/v1/responses")
        self.assertEqual(seen["authorization"], "Bearer test-openai-key")
        self.assertEqual(body["model"], "requested-model")
        image = body["input"][0]["content"][1]["image_url"]
        self.assertTrue(image.startswith("data:image/png;base64,"))
        self.assertEqual(result.text, "Fixture description")
        self.assertEqual(result.served_model, "served-openai-model")
        self.assertEqual((result.input_tokens, result.output_tokens), (12, 4))

    def test_openai_image_edit_sends_multipart_and_validates_result(self):
        output = image_bytes(color=(10, 30, 50))
        seen = {}

        def handler(request):
            seen["content_type"] = request.headers["Content-Type"]
            seen["body"] = request.read()
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(output).decode()}],
                "model": "served-image-model",
            })

        adapter = OpenAIProvider(self.settings, self.transport(handler))
        result = adapter.edit("requested-image-model", "edit", self.image, self.media_type)
        self.assertTrue(seen["content_type"].startswith("multipart/form-data;"))
        self.assertIn(b'name="model"', seen["body"])
        self.assertIn(b"requested-image-model", seen["body"])
        self.assertEqual(result.image, output)
        self.assertEqual(result.served_model, "served-image-model")

    def test_gemini_analysis_uses_inline_bytes_and_header_key(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={
                "id": "interaction-fixture", "model": "gemini-served",
                "output_text": "Fixture result",
                "usage": {"input_tokens": 8, "output_tokens": 3},
            })

        adapter = GeminiProvider(self.settings, self.transport(handler))
        result = adapter.analyze("gemini-requested", "describe", self.image, self.media_type)
        self.assertEqual(seen["url"], "https://generativelanguage.googleapis.com/v1beta/interactions")
        self.assertEqual(seen["headers"]["x-goog-api-key"], "test-gemini-key")
        self.assertNotIn("test-gemini-key", seen["url"])
        self.assertEqual(seen["body"]["model"], "gemini-requested")
        self.assertEqual(
            base64.b64decode(seen["body"]["input"][1]["data"]), self.image
        )
        self.assertEqual(result.text, "Fixture result")
        self.assertEqual(result.served_model, "gemini-served")

    def test_gemini_editing_extracts_image_output(self):
        output = image_bytes(color=(5, 6, 7))

        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(body["response_format"]["type"], "image")
            return httpx.Response(200, json={
                "model": "gemini-image-served",
                "output_image": {"data": base64.b64encode(output).decode()},
            })

        result = GeminiProvider(
            self.settings, self.transport(handler)
        ).edit("gemini-image-requested", "edit", self.image, self.media_type)
        self.assertEqual(result.image, output)
        self.assertEqual(result.served_model, "gemini-image-served")

    def test_provider_result_metadata_is_validated_for_both_adapters(self):
        for provider, request_header in (
            (OpenAIProvider, "x-request-id"),
            (GeminiProvider, "x-goog-request-id"),
        ):
            with self.subTest(provider=provider.name):
                def handler(request):
                    return httpx.Response(
                        200,
                        headers={request_header: "header-request-id"},
                        json={
                            "output_text": "ok",
                            "usage": {
                                "cost_usd": "NaN",
                                "input_tokens": True,
                                "output_tokens": 2,
                            },
                        },
                    )

                result = provider(self.settings, self.transport(handler)).analyze(
                    "model", "prompt", self.image, self.media_type
                )
                self.assertIsNone(result.cost_usd)
                self.assertIsNone(result.input_tokens)
                self.assertEqual(result.output_tokens, 2)
                self.assertEqual(result.provider_request_id, "header-request-id")

    def test_http_errors_are_redacted_and_429_retries_are_bounded(self):
        calls = 0

        def handler(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "0"},
                    json={"message": "private provider payload"},
                )
            return httpx.Response(200, json={"output_text": "ok"})

        settings = self.settings.model_copy(update={"max_retries": 1})
        result = OpenAIProvider(settings, self.transport(handler)).analyze(
            "model", "prompt", self.image, self.media_type
        )
        self.assertEqual(result.text, "ok")
        self.assertEqual(calls, 2)

        def error_handler(request):
            return httpx.Response(400, json={"message": "private provider payload"})

        with self.assertRaises(ProviderError) as caught:
            OpenAIProvider(self.settings, self.transport(error_handler)).analyze(
                "model", "prompt", self.image, self.media_type
            )
        self.assertNotIn("private provider payload", str(caught.exception))
        self.assertEqual(caught.exception.code, "http_400")

    def test_timeout_and_retry_limit(self):
        calls = 0

        def timeout_handler(request):
            raise httpx.ReadTimeout("private request data")

        with self.assertRaises(ProviderError) as caught:
            OpenAIProvider(self.settings, self.transport(timeout_handler)).analyze(
                "model", "prompt", self.image, self.media_type
            )
        self.assertEqual(caught.exception.code, "timeout")
        self.assertNotIn("private request data", str(caught.exception))

        def rate_limit_handler(request):
            nonlocal calls
            calls += 1
            return httpx.Response(429, headers={"Retry-After": "0"})

        with self.assertRaises(ProviderError):
            GeminiProvider(self.settings, self.transport(rate_limit_handler)).analyze(
                "model", "prompt", self.image, self.media_type
            )
        self.assertEqual(calls, 3)

    def test_capability_ledger_distinguishes_evidence_levels(self):
        values = {row.status.value for row in capabilities_for("openai")}
        self.assertTrue({"documented", "fixture-verified", "unsupported", "unverified"} <= values)
        with self.assertRaises(ValueError):
            capabilities_for("unknown")
        with self.assertRaises(UnsupportedCapability):
            from portraitune.providers.openai import _image_suffix
            _image_suffix("image/heic")


if __name__ == "__main__":
    unittest.main()
