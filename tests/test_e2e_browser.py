"""E2E no navegador real (Playwright + Chromium do sistema). Opt-in: NEXUS_E2E=1.

Cobre o caminho que um usuário percorre: login (com validação de formulário), menu da
conta por teclado, Central de Integrações com o catálogo real e todo campo com rótulo visível.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

CHROMIUM = os.environ.get("NEXUS_E2E_BROWSER") or shutil.which("chromium") or shutil.which("google-chrome")
SENHA = "ficticio-e2e-senha-longa-1"

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


@unittest.skipUnless(os.environ.get("NEXUS_E2E") == "1" and sync_playwright and CHROMIUM,
                     "E2E desligado (defina NEXUS_E2E=1; exige playwright e Chromium)")
class BrowserFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.auth import AuthService
        from agent.dashboard import handler
        from agent.storage import Storage
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name) / ".ai-agent"
        cls.storage = Storage(data / "agent.db", data / "events.jsonl")
        cls.auth = AuthService(data / "auth.db", development=True, open_registration=False)
        cls.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono E2E")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(cls.storage, None, auth_service=cls.auth))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROMIUM, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.storage.close()
        cls.auth.close()
        cls.tmp.cleanup()

    def test_fluxo_completo(self):
        page = self.browser.new_page()
        page.set_default_timeout(30_000)
        page.goto(self.base + "/")
        self.assertTrue(page.url.endswith("/login"))
        page.get_by_role("button", name="Entrar").click()
        self.assertGreaterEqual(page.get_by_role("alert").filter(has_text="Digite").count(), 2)
        self.assertTrue(page.get_by_role("button", name="Entrar").is_enabled())
        page.get_by_label("Email").fill("dono@nexus.test")
        page.get_by_label("Senha").fill(SENHA)
        page.get_by_label("Senha").press("Enter")
        page.wait_for_url(self.base + "/")
        # A sessão aparece no menu da conta (avatar): e-mail e Sair, com teclado.
        conta = page.get_by_role("button", name="Conta de dono@nexus.test")
        conta.click()
        page.get_by_role("menuitem", name="Sair da conta").wait_for()
        page.get_by_text("dono@nexus.test").first.wait_for()
        page.keyboard.press("Escape")
        self.assertEqual(conta.get_attribute("aria-expanded"), "false")

        page.get_by_role("button", name="Integrações").click()
        page.get_by_role("heading", name="Integrações disponíveis").wait_for()
        page.get_by_role("heading", name="Orquestrador de integrações").wait_for()
        unlabeled = page.evaluate("""() => [...document.querySelectorAll('#view-integrations input, #view-integrations textarea, #view-integrations select')]
            .filter(el => el.type !== 'hidden' && !el.labels?.length && !el.getAttribute('aria-label')).map(el => el.id || el.name)""")
        self.assertEqual(unlabeled, [], "campos sem rótulo")
        # Nada de Cyber, ferramentas ou cobrança nesta edição.
        html = page.content()
        for removido in ("Runbooks externos", "Ferramentas Cyber", "Plano e cobrança", "/precos"):
            self.assertNotIn(removido, html)
        page.close()


if __name__ == "__main__":
    unittest.main()
