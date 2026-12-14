"""Read-only integration tests for the local NEXUS dashboard."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode
from urllib.request import urlopen

from agent.dashboard import handler
from tests.test_excellence_engine import Ambiente


class DashboardCapabilitiesTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), handler(self.core.storage, self.amb.vault)
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.core.close()
        self.amb.close()

    def get_json(self, route, timeout=10):
        with urlopen(self.base + route, timeout=timeout) as response:
            self.assertEqual(response.status, 200)
            return json.loads(response.read())

    def test_status_reports_runtime_modules_and_real_configuration_gaps(self):
        status = self.get_json("/api/status")
        modules = {item["id"]: item for item in status["modules"]}

        self.assertEqual(len(modules), 14)
        self.assertEqual(modules["context"]["tone"], "good")
        self.assertEqual(modules["planner"]["status"], "Integrado")
        self.assertEqual(modules["router"]["status"], "Sem modelos verificados")
        self.assertEqual(modules["skills"]["status"], "Nenhuma skill cadastrada")
        self.assertEqual(modules["adaptive"]["status"], "Histórico persistente")
        self.assertEqual(modules["orchestration"]["tone"], "off")
        self.assertIn("API BYOK", modules["external"]["status"])
        self.assertIn("API key", modules["external"]["detail"])
        self.assertEqual(
            {provider["name"] for provider in status["providers"]},
            {"anthropic", "browser", "claude_code", "manual", "mock", "openai", "opencode"},
        )
        self.assertTrue(status["integrity_ok"])

    def test_visual_sections_follow_reference_and_do_not_claim_provider_send(self):
        with urlopen(self.base + "/", timeout=5) as response:
            html = response.read().decode("utf-8")

        self.assertIn(">Início</button>", html)
        self.assertNotIn('data-view="agents"', html)
        self.assertNotIn('id="view-agents"', html)
        self.assertIn("M\u00f3dulos, fases e seguran\u00e7a", html)
        self.assertIn("GA Arco", html)
        self.assertIn("IBM Plex Sans", html)
        self.assertIn("Não recomece do zero.", html)
        self.assertIn("O contexto continua.", html)
        self.assertIn('class="agent-figure agent-idle"', html)
        self.assertIn('id="sync-indicator"', html)
        self.assertIn('id="project-hint"', html)
        self.assertIn('class="workspace-details"', html)
        self.assertIn('data-prompt=', html)
        self.assertIn("prefers-reduced-motion:reduce", html)
        self.assertIn("document.startViewTransition", html)
        self.assertIn("planning-state", html)
        self.assertIn('class="provider-details"', html)
        self.assertIn('class="advanced-options"', html)
        self.assertIn('id="capability-status"', html)
        self.assertNotIn('data-view="security"', html)
        self.assertNotIn('id="view-security"', html)
        self.assertIn("Seguran\u00e7a e corre\u00e7\u00f5es", html)
        self.assertIn('id="guide-details"', html) if 'id="guide-details"' in html else self.assertIn('class="guide-details"', html)
        self.assertIn('id="agent-list"', html)
        self.assertIn('id="issues"', html)
        self.assertIn('id="provider-select"', html)
        self.assertIn('id="send"', html)
        self.assertIn("X-Nexus-CSRF", html)
        self.assertIn("Cada envio exige sua confirma\u00e7\u00e3o", html)
        self.assertIn("/api/prepare", html)
        self.assertIn("Conteúdo exato que será enviado", html)
        self.assertIn("context-reviewed", html)
        self.assertIn("prepared_id", html)
        self.assertIn("SHA-256", html)
        self.assertNotIn("ainda n\u00e3o envia pedidos automaticamente", html)

    def test_serves_original_brand_fonts_from_local_static_assets(self):
        with urlopen(self.base + "/assets/fonts/ga-arco-bold.woff2", timeout=5) as response:
            self.assertEqual(response.headers.get_content_type(), "font/woff2")
            self.assertEqual(response.read(4), b"wOF2")

        with urlopen(self.base + "/assets/fonts/ibm-plex-sans-latin.woff2", timeout=5) as response:
            self.assertEqual(response.headers.get_content_type(), "font/woff2")
            self.assertEqual(response.read(4), b"wOF2")

    def test_plan_route_returns_planner_result_without_external_send(self):
        query = urlencode({
            "project": "exemplo",
            "goal": "Corrigir a sincronizacao do modulo de exportacao em python",
            "max_tokens": "6000",
            "strategy": "qualidade_maxima",
        })
        result = self.get_json("/api/plan?" + query, timeout=90)

        self.assertEqual(result["planner"]["status"], "planner")
        self.assertFalse(result["envio"]["enviado"])
        self.assertIn("motivo", result["envio"])


if __name__ == "__main__":
    unittest.main()
