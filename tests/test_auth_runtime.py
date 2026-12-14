"""Autenticação real no runtime do painel (Fase 1).

Cobre: criação do primeiro dono sem email, membros por papel, cadastro público
fechado, painel inteiro atrás de sessão, papel `viewer` somente leitura,
`/healthz` público e o comando `create-admin`.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import unittest
import unittest.mock
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agent.auth import AuthService, PermissionDeniedError, ValidationError
from agent.auth_runtime import LocalOutbox, build_auth_service
from agent.dashboard import handler
from tests.test_excellence_engine import Ambiente

TOKEN = "nexus-test-csrf-runtime"
SENHA = "senha-de-teste-longa-1"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthService(Path(self.tmp.name) / "auth.db", development=True,
                                open_registration=False)

    def tearDown(self):
        self.auth.close()
        self.tmp.cleanup()

    def test_primeiro_dono_entra_sem_verificacao_de_email(self):
        self.assertEqual(self.auth.user_count(), 0)
        owner = self.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        self.assertEqual(owner["role"], "owner")
        session = self.auth.login("dono@nexus.test", SENHA)
        self.assertIn("owner", session.principal.roles)

    def test_bootstrap_so_funciona_com_banco_vazio(self):
        self.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        with self.assertRaises(PermissionDeniedError):
            self.auth.bootstrap_owner("outro@nexus.test", SENHA, display_name="Outro")

    def test_dono_adiciona_membro_na_mesma_organizacao(self):
        self.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        dono = self.auth.login("dono@nexus.test", SENHA).principal
        self.auth.add_member(dono, "leitor@nexus.test", SENHA, display_name="Leitor", role="viewer")
        leitor = self.auth.login("leitor@nexus.test", SENHA).principal
        self.assertEqual(leitor.org_id, dono.org_id)
        self.assertEqual(leitor.roles, ("viewer",))
        with self.assertRaises(PermissionDeniedError):
            self.auth.add_member(leitor, "x@nexus.test", SENHA, display_name="X", role="member")
        with self.assertRaises(ValidationError):
            self.auth.add_member(dono, "y@nexus.test", SENHA, display_name="Y", role="superuser")

    def test_cadastro_publico_fechado(self):
        response = self.auth.dispatch("POST", "/api/auth/register", {
            "email": "a@nexus.test", "password": SENHA, "display_name": "A"})
        self.assertEqual(response.status, 403)
        self.assertEqual(self.auth.user_count(), 0)


class OutboxTests(unittest.TestCase):
    def test_build_em_producao_usa_caixa_local_protegida(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = build_auth_service(Path(tmp))
            try:
                self.assertFalse(auth.development)
                auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
                auth.request_password_reset("dono@nexus.test")
                arquivos = list((Path(tmp) / "outbox").glob("*.json"))
                self.assertEqual(len(arquivos), 1)
                self.assertEqual(stat.S_IMODE(arquivos[0].stat().st_mode), 0o600)
                self.assertEqual(json.loads(arquivos[0].read_text())["purpose"], "password_reset")
            finally:
                auth.close()

    def test_outbox_recusa_proposito_desconhecido(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                LocalOutbox(Path(tmp))("phishing", "a@nexus.test", "x" * 32)


class DashboardGateTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthService(Path(self.tmp.name) / "auth.db", development=True,
                                open_registration=False)
        self.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        dono = self.auth.login("dono@nexus.test", SENHA).principal
        self.auth.add_member(dono, "leitor@nexus.test", SENHA, display_name="Leitor", role="viewer")
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.core.storage, self.amb.vault, csrf_token=TOKEN, auth_service=self.auth))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(_NoRedirect)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.auth.close()
        self.core.close()
        self.amb.close()
        self.tmp.cleanup()

    def _req(self, method, path, payload=None, cookie=None):
        headers = {"Origin": self.base, "X-Nexus-CSRF": TOKEN}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            with self.opener.open(Request(self.base + path, data=data, headers=headers,
                                          method=method), timeout=30) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            return error.code, error.headers, error.read()

    def _login(self, email):
        status, headers, _ = self._req("POST", "/api/auth/login",
                                       {"email": email, "password": SENHA})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_pagina_sem_sessao_redireciona_para_login(self):
        status, headers, _ = self._req("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_pagina_de_login_e_publica_e_tem_formulario_rotulado(self):
        status, headers, body = self._req("GET", "/login")
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertIn('<label for="email"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertNotIn("disabled", html.split("<form", 1)[1].split("</form>", 1)[0])

    def test_api_sem_sessao_responde_401(self):
        for path in ("/api/state", "/api/status", "/api/projects"):
            with self.subTest(path=path):
                status, _, _ = self._req("GET", path)
                self.assertEqual(status, 401)
        status, _, _ = self._req("POST", "/api/projects", {"name": "X"})
        self.assertEqual(status, 401)

    def test_com_sessao_o_painel_abre(self):
        cookie = self._login("dono@nexus.test")
        status, _, body = self._req("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("nexus-session-bar", body.decode())
        status, _, _ = self._req("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, 200)

    def test_viewer_le_mas_nao_escreve(self):
        cookie = self._login("leitor@nexus.test")
        status, _, _ = self._req("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, 200)
        status, _, body = self._req("POST", "/api/projects", {"name": "Proibido"}, cookie=cookie)
        self.assertEqual(status, 403)
        self.assertIn("leitura", json.loads(body)["error"])

    def test_healthz_e_publico_e_nao_vaza_dados(self):
        status, _, body = self._req("GET", "/healthz")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(set(data), {"status", "database", "auth"})


class CliTests(unittest.TestCase):
    def test_create_admin_cria_o_dono_uma_unica_vez(self):
        from agent.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            env = {"NEXUS_ADMIN_PASSWORD": SENHA}
            with unittest.mock.patch.dict(os.environ, env):
                self.assertEqual(main(["create-admin", "--workspace", str(ws),
                                       "--email", "dono@nexus.test", "--name", "Dono"]), 0)
                self.assertEqual(main(["create-admin", "--workspace", str(ws),
                                       "--email", "outro@nexus.test", "--name", "Outro"]), 2)
            with unittest.mock.patch.dict(os.environ, env):
                self.assertEqual(main(["create-user", "--workspace", str(ws), "--email",
                                       "leitor@nexus.test", "--name", "Leitor",
                                       "--member-role", "viewer"]), 0)
            with unittest.mock.patch.dict(os.environ, {"NEXUS_ADMIN_PASSWORD": "ficticio-outra-senha-2"}):
                self.assertEqual(main(["reset-password", "--workspace", str(ws),
                                       "--email", "dono@nexus.test"]), 0)
            auth = build_auth_service(ws / ".ai-agent")
            try:
                self.assertEqual(auth.user_count(), 2)
                self.assertEqual(auth.login("leitor@nexus.test", SENHA).principal.roles, ("viewer",))
                auth.login("dono@nexus.test", "ficticio-outra-senha-2")
            finally:
                auth.close()


if __name__ == "__main__":
    unittest.main()
