"""CSRF-guarded local dashboard send routes; provider calls are mocked."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.adapters import MockProvider
from agent.browser_adapter import BrowserProvider
from agent.dashboard import handler
from agent.gateway import ProviderRegistry
from tests.test_excellence_engine import Ambiente


class DashboardSendTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.provider = MockProvider(reply="Resposta simulada do provedor.")
        self.registry = ProviderRegistry()
        self.registry.register(self.provider)
        self.registry.register(BrowserProvider())
        self.token = "nexus-test-csrf-token"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(
                self.core.storage,
                self.amb.vault,
                provider_registry=self.registry,
                csrf_token=self.token,
                allowed_providers={"mock", "browser"},
            ),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.core.close()
        self.amb.close()

    def post(self, path, payload, token=None, origin=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Nexus-CSRF"] = token
        if origin is not None:
            headers["Origin"] = origin
        request = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        return urlopen(request, timeout=15)

    def prepare(self, message, conversation_id=None, provider="mock"):
        payload = {
            "project": "exemplo",
            "message": message,
            "provider": provider,
            "max_tokens": 6000,
            "strategy": "qualidade_maxima",
        }
        if conversation_id:
            payload["conversation_id"] = conversation_id
        with self.post("/api/prepare", payload, token=self.token, origin=self.base) as response:
            return json.loads(response.read())

    def send_prepared(self, prepared, message, provider="mock"):
        payload = {
            "provider": provider,
            "message": message,
            "max_tokens": 6000,
            "prepared_id": prepared["id"],
        }
        with self.post(
            f"/api/conversations/{prepared['conversation']}/turn",
            payload, token=self.token, origin=self.base,
        ) as response:
            return json.loads(response.read())

    def test_home_injects_per_process_csrf_token(self):
        with urlopen(self.base + "/", timeout=5) as response:
            html = response.read().decode("utf-8")
        self.assertIn(f'const CSRF_TOKEN = "{self.token}"', html)

    def test_send_creates_persistent_conversation_and_turn(self):
        message = "Corrija o modulo e explique a alteracao."
        prepared_response = self.prepare(message)
        prepared = prepared_response["prepared"]
        result = self.send_prepared(prepared, message)

        self.assertEqual(result["turn"]["status"], "answered")
        self.assertEqual(result["conversation"]["id"], prepared["conversation"])
        self.assertEqual(result["turn"]["prepared_id"], prepared["id"])
        self.assertEqual(len(result["executions"]), 1)
        self.assertEqual(self.provider.calls, 1)

    def test_follow_up_turn_reuses_persisted_conversation_history(self):
        first_message = "Primeira pergunta"
        first_prepared = self.prepare(first_message)["prepared"]
        first = self.send_prepared(first_prepared, first_message)
        conversation_id = first["conversation"]["id"]

        second_message = "Segunda pergunta"
        second_prepared = self.prepare(second_message, conversation_id=conversation_id)["prepared"]
        second = self.send_prepared(second_prepared, second_message)

        self.assertTrue(second["turn"]["history_resent"])
        self.assertEqual(self.provider.calls, 2)

    def test_missing_csrf_token_is_rejected_before_provider_call(self):
        payload = {
            "project": "exemplo",
            "goal": "Tarefa",
            "provider": "mock",
            "message": "Nao deve enviar",
        }
        with self.assertRaises(HTTPError) as caught:
            self.post("/api/send", payload, token="wrong", origin=self.base)
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.provider.calls, 0)

    def test_cross_origin_post_is_rejected(self):
        payload = {
            "project": "exemplo",
            "goal": "Tarefa",
            "provider": "mock",
            "message": "Nao deve enviar",
        }
        with self.assertRaises(HTTPError) as caught:
            self.post(
                "/api/send",
                payload,
                token=self.token,
                origin="http://evil.example",
            )
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.provider.calls, 0)

    def test_blocked_browser_provider_cannot_be_used_for_send(self):
        payload = {
            "project": "exemplo",
            "provider": "browser",
            "message": "Nao deve enviar",
            "max_tokens": 6000,
            "strategy": "qualidade_maxima",
        }
        with self.assertRaises(HTTPError) as caught:
            self.post("/api/prepare", payload, token=self.token, origin=self.base)
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(self.provider.calls, 0)


if __name__ == "__main__":
    unittest.main()
