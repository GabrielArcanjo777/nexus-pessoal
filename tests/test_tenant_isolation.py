"""Isolamento por organização (modelo silo) e autoria das escritas (Fase 2).

Uma instância/workspace pertence a UMA organização: a do dono criado no bootstrap.
Conta de outra organização que exista no banco de contas não entra nos dados, mesmo
com sessão válida. Toda escrita feita pelo painel grava o ator (user_id/org_id) no
log de eventos — sem email, para não espalhar dado pessoal pela trilha de auditoria.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.auth import AuthService
from agent.dashboard import handler
from agent.request_context import actor_scope, current_actor
from tests.test_excellence_engine import Ambiente

TOKEN = "nexus-test-csrf-tenant"
SENHA = "ficticio-senha-longa-1"


class ActorContextTests(unittest.TestCase):
    def test_escopo_do_ator_e_restaurado(self):
        self.assertIsNone(current_actor())
        with actor_scope({"user_id": "u1", "org_id": "o1"}):
            self.assertEqual(current_actor()["user_id"], "u1")
        self.assertIsNone(current_actor())

    def test_evento_grava_o_ator_quando_existe(self):
        amb = Ambiente(None)
        core = amb.core()
        try:
            from agent.models import Entity
            with actor_scope({"user_id": "usr_x", "org_id": "org_y"}):
                core.storage.save(Entity(id="FACT-ATOR", kind="fact", title="t"))
            evento = [e for e in core.storage.events() if e.get("entity_id") == "FACT-ATOR"][-1]
            self.assertEqual(evento["actor"], {"user_id": "usr_x", "org_id": "org_y"})
        finally:
            core.close()
            amb.close()


class SiloTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.tmp = tempfile.TemporaryDirectory()
        # Banco de contas que já teve cadastro aberto: duas organizações existem.
        aberto = AuthService(Path(self.tmp.name) / "auth.db", development=True)
        aberto.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        token = aberto.register("intruso@outra.test", SENHA, display_name="Intruso")["verification_token"]
        aberto.verify_email(token)
        aberto.close()
        self.auth = AuthService(Path(self.tmp.name) / "auth.db", development=True,
                                open_registration=False)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.core.storage, self.amb.vault, csrf_token=TOKEN, auth_service=self.auth))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.auth.close()
        self.core.close()
        self.amb.close()
        self.tmp.cleanup()

    def _req(self, method, path, payload=None, cookie=None):
        headers = {"Origin": self.base, "X-Nexus-CSRF": TOKEN, "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            with urlopen(Request(self.base + path, data=data, headers=headers, method=method),
                         timeout=30) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def _login(self, email):
        status, headers, _ = self._req("POST", "/api/auth/login", {"email": email, "password": SENHA})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_conta_de_outra_organizacao_nao_le_nem_escreve(self):
        cookie = self._login("intruso@outra.test")
        for method, path, payload in (("GET", "/api/state", None),
                                      ("GET", "/api/projects", None),
                                      ("POST", "/api/projects", {"name": "Invasão"})):
            with self.subTest(path=path, method=method):
                status, _, body = self._req(method, path, payload, cookie=cookie)
                self.assertEqual(status, 403)
                self.assertIn("organização", json.loads(body)["error"])

    def test_escrita_pelo_painel_registra_o_ator(self):
        cookie = self._login("dono@nexus.test")
        status, _, body = self._req("POST", "/api/projects",
                                    {"name": "Projeto Auditado", "description": "teste"}, cookie=cookie)
        self.assertIn(status, (200, 201), body)
        eventos = [e for e in self.core.storage.events() if e.get("actor")]
        self.assertTrue(eventos)
        ator = eventos[-1]["actor"]
        self.assertTrue(ator["user_id"].startswith("usr"))
        self.assertTrue(ator["org_id"].startswith("org"))
        self.assertNotIn("dono@nexus.test", json.dumps(ator))


if __name__ == "__main__":
    unittest.main()
