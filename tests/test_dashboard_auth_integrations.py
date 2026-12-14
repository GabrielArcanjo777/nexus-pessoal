"""Isolamento por usuário nas rotas de integrações quando há sessão real.

Fluxo: cadastro → verificação de email → login → cookie de sessão → rotas da
Central de Integrações. Sem sessão a rota responde 401 e nada é gravado; com
sessão, cada dono enxerga só a própria credencial.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.auth import AuthService
from agent.dashboard import handler
from tests.test_excellence_engine import Ambiente

TOKEN = "nexus-test-csrf-auth"


class AuthIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthService(self.tmp.name + "/auth.db", development=True)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.core.storage, self.amb.vault, csrf_token=TOKEN,
                    auth_service=self.auth),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.auth.close()
        self.core.close()
        self.amb.close()
        self.tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def _request(self, method, path, payload=None, cookie=None, token=TOKEN,
                 auth_csrf=None):
        headers = {"Content-Type": "application/json", "Origin": self.base}
        if token is not None:
            headers["X-Nexus-CSRF"] = token
        if auth_csrf:
            headers["X-Nexus-Auth-CSRF"] = auth_csrf
        if cookie:
            headers["Cookie"] = cookie
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(self.base + path, data=data, headers=headers, method=method)
        with urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}, response.headers

    def _call(self, method, path, payload=None, cookie=None, token=TOKEN,
              expect=200, auth_csrf=None):
        esperados = expect if isinstance(expect, (tuple, set, list)) else (expect,)
        try:
            status, body, headers = self._request(method, path, payload, cookie, token,
                                                  auth_csrf)
        except HTTPError as error:
            raw = error.read()
            error.close()
            self.assertIn(error.code, esperados, raw)
            return json.loads(raw) if raw else {}
        self.assertIn(status, esperados, body)
        return body

    def _login(self, email, password="SenhaForte!123"):
        """Registra, verifica e devolve o cookie de sessão."""
        reg = self._call("POST", "/api/auth/register",
                         {"email": email, "password": password,
                          "display_name": email.split("@")[0],
                          "organization_name": "Org " + email.split("@")[0]},
                         expect=(200, 201))
        self._call("POST", "/api/auth/verify-email",
                   {"token": reg["verification_token"]})
        try:
            status, body, headers = self._request(
                "POST", "/api/auth/login",
                {"email": email, "password": password})
        except HTTPError as error:
            self.fail(f"login falhou: {error.read()}")
        return headers.get("Set-Cookie", "").split(";")[0]

    def _auth_csrf(self, cookie: str) -> str:
        corpo = self._call("GET", "/api/auth/session", cookie=cookie, token=None)
        self.assertTrue(corpo.get("authenticated"), corpo)
        return corpo["principal"]["csrf_token"]

    # -- testes -----------------------------------------------------------
    def test_sem_sessao_as_rotas_de_integracao_retornam_401(self):
        erro = self._call("GET", "/api/integrations", token=None, expect=401)
        self.assertIn("Sessão", erro["error"])
        # Sem token CSRF do painel a escrita já cai na guarda de origem.
        erro = self._call("POST", "/api/integrations/local_storage/authorize",
                          {}, token=None, expect=403)
        self.assertIn("local", erro["error"])
        # Com CSRF válido mas sem sessão, a Central responde 401.
        erro = self._call("POST", "/api/integrations/local_storage/authorize",
                          {}, expect=401)
        self.assertIn("Sessão", erro["error"])
        # Nada foi criado para um visitante anônimo.
        self.assertEqual([e for e in self.core.storage.list(kind="state")
                          if e.origin == "integration_center"], [])

    def test_sessao_valida_libera_o_catalogo(self):
        cookie = self._login("dono@exemplo.test")
        body = self._call("GET", "/api/integrations", cookie=cookie, token=None)
        self.assertNotEqual(body["owner"], "local")
        self.assertTrue(body["owner"].startswith("org_"), body["owner"])
        self.assertIn("-usr_", body["owner"])
        self.assertTrue(body["integrations"])

    def test_credenciais_de_dois_usuarios_nao_cruzam(self):
        cookie_a = self._login("alice@exemplo.test")
        cookie_b = self._login("bob@exemplo.test")
        from pathlib import Path
        pasta = Path(self.core.storage.db_path).resolve().parent.parent / "armazenamento"
        pasta.mkdir(exist_ok=True)
        raiz = str(pasta)

        self._call("POST", "/api/integrations/local_storage/configure",
                   {"config": {"root": raiz}}, cookie=cookie_a)
        self._call("POST", "/api/integrations/local_storage/authorize",
                   {}, cookie=cookie_a)
        self._call("POST", "/api/integrations/local_storage/test",
                   {}, cookie=cookie_a)

        visto_a = self._call("GET", "/api/integrations/local_storage",
                             cookie=cookie_a, token=None)
        visto_b = self._call("GET", "/api/integrations/local_storage",
                             cookie=cookie_b, token=None)
        self.assertEqual(visto_a["state"], "healthy")
        self.assertEqual(visto_b["state"], "disconnected")
        self.assertFalse(visto_b["authorized"])
        self.assertFalse(visto_b["secret"]["configured"])
        self.assertNotEqual(visto_a["owner"], visto_b["owner"])

        # Bob não consegue executar a integração que configurou Alice: ela
        # nem existe para ele (estado inicial) e a execução é recusada.
        erro = self._call("POST", "/api/integrations/local_storage/execute",
                          {"operation": "list_files", "arguments": {}},
                          cookie=cookie_b, expect=(400, 403))
        self.assertIn("desconectada", erro["error"])

        # Alice executa a dela.
        corpo = self._call("POST", "/api/integrations/local_storage/execute",
                           {"operation": "list_files", "arguments": {}},
                           cookie=cookie_a)
        self.assertFalse(corpo["write"])

    def test_sessao_expirada_e_revogada_deixa_de_liberar(self):
        cookie = self._login("revoga@exemplo.test")
        self._call("GET", "/api/integrations", cookie=cookie, token=None)
        self._call("POST", "/api/auth/logout", {}, cookie=cookie,
                   auth_csrf=self._auth_csrf(cookie))
        erro = self._call("GET", "/api/integrations", cookie=cookie,
                          token=None, expect=401)
        self.assertIn("Sessão", erro["error"])

    def test_sessao_e_obrigatoria_mesmo_com_csrf_valido(self):
        cookie = self._login("csrf@exemplo.test")
        # CSRF certo mas sem cookie de sessão não abre a Central.
        erro = self._call("GET", "/api/integrations", cookie=None, token=TOKEN,
                          expect=401)
        self.assertIn("Sessão", erro["error"])
        self.assertIn("Sessão", erro["error"])
        self.assertTrue(cookie)

    def test_login_errado_nao_gera_sessao(self):
        self._call("POST", "/api/auth/register",
                   {"email": "certo@exemplo.test", "password": "SenhaForte!123",
                    "display_name": "certo"}, expect=(200, 201))
        erro = self._call("POST", "/api/auth/login",
                          {"email": "certo@exemplo.test", "password": "Errada!123456"},
                          expect=401)
        self.assertEqual(erro.get("error"), "authentication_failed")


if __name__ == "__main__":
    unittest.main()
