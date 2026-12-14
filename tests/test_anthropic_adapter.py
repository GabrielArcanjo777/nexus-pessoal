"""Anthropic Messages API adapter tests; all HTTP is mocked."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from agent.adapters import AnthropicMessagesProvider
from agent.gateway import (
    ConnectionState,
    InterfaceChanged,
    ProviderTimeout,
    ProviderUnavailable,
    default_registry,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


class AnthropicMessagesProviderTests(unittest.TestCase):
    def provider(self, **kwargs):
        return AnthropicMessagesProvider(
            model="claude-test-model",
            api_key="test-key-never-real",
            max_tokens=1234,
            **kwargs,
        )

    def test_missing_credentials_are_reported_without_network(self):
        provider = AnthropicMessagesProvider(model=None, api_key=None)
        self.assertFalse(provider.availability().available)
        self.assertEqual(
            provider.availability().resolved_state(), ConnectionState.NOT_CONFIGURED
        )
        self.assertIn("ANTHROPIC_API_KEY", provider.availability().requires)
        self.assertIn("ANTHROPIC_MODEL", provider.availability().requires)
        with patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ProviderUnavailable):
                provider.send("prompt", {})
            urlopen.assert_not_called()

    def test_sends_official_messages_payload_and_parses_text_and_usage(self):
        provider = self.provider()
        payload = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-test-model",
            "content": [
                {"type": "text", "text": "Resposta do Claude."},
                {"type": "tool_use", "id": "toolu_1", "name": "unused", "input": {}},
            ],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 91, "output_tokens": 17},
        }
        with patch("urllib.request.urlopen", return_value=FakeResponse(payload)) as urlopen:
            result = provider.send("contexto compilado", {"token_estimate": 91})

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["authorization"], "Bearer test-key-never-real")
        self.assertEqual(headers["anthropic-version"], "2026-10-21")
        self.assertEqual(headers["content-type"], "application/json")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["model"], "claude-test-model")
        self.assertEqual(body["max_tokens"], 1234)
        self.assertEqual(body["messages"], [{"role": "user", "content": "contexto compilado"}])
        self.assertEqual(result["text"], "Resposta do Claude.")
        self.assertEqual(result["model"], "claude-test-model")
        self.assertEqual(result["usage"], {"input_tokens": 91, "output_tokens": 17})
        self.assertFalse(provider.resumes_conversation)

    def test_http_401_is_a_credential_error_not_a_retry(self):
        provider = self.provider()
        error = HTTPError(
            "https://api.anthropic.com/v1/messages",
            401,
            "Unauthorized",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"invalid_api_key"}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderUnavailable):
                provider.send("prompt", {})

    def test_http_429_is_rate_limited_and_typed(self):
        provider = self.provider()
        error = HTTPError(
            "https://api.anthropic.com/v1/messages",
            429,
            "Rate limited",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"rate_limit"}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderTimeout) as caught:
                provider.send("prompt", {})
        self.assertTrue(caught.exception.retryable)

    def test_unrecognized_response_shape_is_not_silently_accepted(self):
        provider = self.provider()
        with patch(
            "urllib.request.urlopen",
            return_value=FakeResponse({"model": "claude-test-model", "content": []}),
        ):
            with self.assertRaises(InterfaceChanged):
                provider.send("prompt", {})

    def test_default_registry_exposes_anthropic_as_not_configured(self):
        status = {item["name"]: item for item in default_registry().status()}
        self.assertIn("anthropic", status)
        self.assertEqual(status["anthropic"]["state"], ConnectionState.NOT_CONFIGURED.name)
        self.assertEqual(status["anthropic"]["mode"], "auto")


if __name__ == "__main__":
    unittest.main()
