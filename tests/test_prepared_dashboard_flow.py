import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path

from agent.adapters import MockProvider
from agent.dashboard import handler
from agent.gateway import ProviderRegistry
from agent.storage import Storage


CONTRACT = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto temporário para testar o envio preparado.\n\n"
    "## Responsabilidades\nAtuar como executor.\n"
    "### Limites\n- Não publicar sem aprovação.\n\n"
    "## Requisitos\n- Preservar o contexto revisado.\n"
    "### Critérios de aceite\n- O payload enviado deve ser idêntico ao aprovado.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
)


class CapturingMockProvider(MockProvider):
    def __init__(self):
        super().__init__(reply="resposta simulada")
        self.prompts = []

    def send(self, prompt, context):
        self.prompts.append(prompt)
        return super().send(prompt, context)


class PreparedDashboardFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        project = self.vault / "02 - Projetos" / "Exemplo"
        project.mkdir(parents=True)
        (project / "AOP.md").write_text(CONTRACT, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.storage = Storage(data / "agent.db", data / "events.jsonl")
        from agent.context_core import ContextPort
        bootstrap = ContextPort(self.storage, self.vault)
        bootstrap.sync()
        self.provider = CapturingMockProvider()
        registry = ProviderRegistry()
        registry.register(self.provider)
        self.token = "test-csrf-token"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.storage, self.vault, provider_registry=registry,
                    csrf_token=self.token, allowed_providers={"mock"}),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    def post(self, path, payload):
        request = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": self.base,
                "X-Nexus-CSRF": self.token,
            },
            method="POST",
        )
        with urlopen(request, timeout=30) as response:
            self.assertEqual(response.status, 200)
            return json.loads(response.read())

    def test_prepare_preview_and_provider_receive_identical_prompt(self):
        message = "Corrigir o fluxo e preservar o conteúdo revisado"
        prepared_response = self.post("/api/prepare", {
            "project": "exemplo",
            "message": message,
            "max_tokens": 6000,
            "strategy": "qualidade_maxima",
            "provider": "mock",
        })
        prepared = prepared_response["prepared"]
        self.assertIn("Pacote de contexto", prepared["prompt"])
        self.assertEqual(len(prepared["digest"]), 64)
        self.assertFalse(prepared_response["plan"]["envio"]["enviado"])

        sent = self.post(
            f"/api/conversations/{prepared['conversation']}/turn",
            {
                "provider": "mock",
                "message": message,
                "max_tokens": 6000,
                "prepared_id": prepared["id"],
            },
        )
        self.assertEqual(self.provider.prompts, [prepared["prompt"]])
        self.assertEqual(sent["turn"]["prepared_id"], prepared["id"])
        self.assertEqual(sent["turn"]["context_digest"], prepared["digest"][:16])

    def test_dashboard_refuses_send_without_prepared_context(self):
        request = Request(
            self.base + "/api/send",
            data=json.dumps({
                "provider": "mock",
                "message": "não enviar sem pacote",
                "project": "exemplo",
                "goal": "não enviar sem pacote",
                "max_tokens": 6000,
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": self.base,
                "X-Nexus-CSRF": self.token,
            },
            method="POST",
        )
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=10)
        self.assertEqual(error.exception.code, 400)
        self.assertEqual(self.provider.calls, 0)


if __name__ == "__main__":
    unittest.main()
