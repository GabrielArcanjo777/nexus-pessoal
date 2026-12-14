"""Regressão da falha: membro lia/gravava qualquer arquivo do servidor via local_storage.

Duas barreiras: integrações de arquivo exigem owner/admin, e nenhuma raiz, alvo ou
ferramenta alcança a pasta de dados do NEXUS (.ai-agent: contas, cofre, credenciais).
"""
from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.integration_api import build_center
from agent.integration_center import IntegrationError
from agent.request_context import actor_scope
from agent.storage import Storage

OWNER = {"user_id": "usr_dono", "org_id": "org_1", "roles": ["owner"]}
MEMBER = {"user_id": "usr_membro", "org_id": "org_1", "roles": ["member"]}
SENHA = "ficticio-senha-longa-fs-1"


class Workspace:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.data = self.root / ".ai-agent"
        self.storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        (self.data / "auth.db").write_bytes(b"segredo-das-contas")
        self.pasta = self.root / "armazenamento"
        self.pasta.mkdir()
        (self.pasta / "relatorio.txt").write_text("ok", encoding="utf-8")

    def close(self):
        self.storage.close()
        self.tmp.cleanup()


class CenterTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.center = build_center(self.ws.storage, "org_1:usr_x")

    def tearDown(self):
        self.ws.close()

    def _configure(self, root, actor=OWNER):
        with actor_scope(actor):
            self.center.configure("local_storage", config={"root": str(root)})
            self.center.authorize("local_storage")

    def test_membro_nao_configura_nem_executa(self):
        with actor_scope(MEMBER), self.assertRaises(IntegrationError) as caught:
            self.center.configure("local_storage", config={"root": str(self.ws.pasta)})
        self.assertEqual((caught.exception.kind, caught.exception.status), ("forbidden", 403))
        self._configure(self.ws.pasta)
        for call in (lambda: self.center.execute("local_storage", "list_files"),
                     lambda: self.center.test("local_storage"),
                     lambda: self.center.authorize("local_storage")):
            with self.subTest(call=call), actor_scope(MEMBER), self.assertRaises(IntegrationError) as caught:
                call()
            self.assertEqual(caught.exception.status, 403)

    def test_raiz_fora_do_workspace_ou_na_pasta_de_dados_e_recusada(self):
        for root in ("/", "/etc", str(Path.home()), str(self.ws.data), str(self.ws.data / "secrets")):
            with self.subTest(root=root), actor_scope(OWNER), self.assertRaises(IntegrationError) as caught:
                self.center.configure("local_storage", config={"root": root})
            self.assertEqual(caught.exception.kind, "invalid_config")

    def test_raiz_no_workspace_nao_alcanca_a_pasta_de_dados(self):
        self._configure(self.ws.root)
        with actor_scope(OWNER):
            listados = {item["path"] for item in self.center.execute("local_storage", "list_files")["data"]}
            self.assertIn("armazenamento/relatorio.txt", listados)
            self.assertFalse([p for p in listados if p.startswith(".ai-agent")])
            for operation, extra in (("read_file", {}),
                                     ("write_file", {"content_base64": base64.b64encode(b"x").decode()})):
                with self.subTest(operation=operation), self.assertRaises(IntegrationError):
                    self.center.execute("local_storage", operation, {"path": ".ai-agent/auth.db", **extra},
                                        approved=True)
        self.assertEqual((self.ws.data / "auth.db").read_bytes(), b"segredo-das-contas")

    def test_configuracao_antiga_com_raiz_ampla_e_barrada_no_uso(self):
        self._configure(self.ws.pasta)
        entity = self.ws.storage.get(self.center._entity_id("local_storage"))
        entity.metadata["config"]["root"] = "/"
        self.ws.storage.save(entity)
        with actor_scope(OWNER), self.assertRaises(IntegrationError) as caught:
            self.center.execute("local_storage", "read_file", {"path": "etc/passwd"})
        self.assertIn("fora da pasta do workspace", str(caught.exception))

    def test_exportacao_nao_le_pasta_de_dados_nem_arquivo_qualquer(self):
        (self.ws.data / "export.json").write_text("[]", encoding="utf-8")
        (self.ws.pasta / "notas.txt").write_text("x", encoding="utf-8")
        for path in (self.ws.data / "export.json", self.ws.pasta / "notas.txt", self.ws.data / "auth.db"):
            with self.subTest(path=path), actor_scope(OWNER), self.assertRaises(IntegrationError):
                self.center.configure("chatgpt_export", config={"export_path": str(path)})
        with actor_scope(MEMBER), self.assertRaises(IntegrationError):
            self.center.configure("chatgpt_export", config={"export_path": str(self.ws.pasta / "notas.txt")})


class HttpMemberTests(unittest.TestCase):
    """O mesmo ataque pela API do painel, com sessão real de membro."""

    def setUp(self):
        from agent.auth import AuthService
        from agent.dashboard import handler
        self.ws = Workspace()
        self.auth = AuthService(self.ws.data / "auth-real.db", development=True, open_registration=False)
        self.auth.bootstrap_owner("dono@nexus.test", SENHA, display_name="Dono")
        self.auth.add_member(self.auth.operator_principal(), "membro@nexus.test", SENHA, display_name="Membro")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.ws.storage, None, csrf_token="fs-csrf",
                                                                    auth_service=self.auth))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.auth.close()
        self.ws.close()

    def post(self, path, payload, cookie=None):
        headers = {"Origin": self.base, "X-Nexus-CSRF": "fs-csrf", "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            with urlopen(Request(self.base + path, data=json.dumps(payload).encode(), headers=headers,
                                 method="POST"), timeout=30) as r:
                return r.status, r.headers, json.loads(r.read())
        except HTTPError as error:
            with error:
                return error.code, error.headers, json.loads(error.read() or b"{}")

    def login(self, email):
        status, headers, _ = self.post("/api/auth/login", {"email": email, "password": SENHA})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_membro_recebe_403_e_dono_recebe_400_para_raiz_ampla(self):
        membro = self.login("membro@nexus.test")
        status, _, body = self.post("/api/integrations/local_storage/configure", {"config": {"root": "/"}},
                                    cookie=membro)
        self.assertEqual(status, 403, body)
        dono = self.login("dono@nexus.test")
        status, _, body = self.post("/api/integrations/local_storage/configure", {"config": {"root": "/"}},
                                    cookie=dono)
        self.assertEqual(status, 400, body)
        status, _, body = self.post("/api/integrations/local_storage/configure",
                                    {"config": {"root": str(self.ws.pasta)}}, cookie=dono)
        self.assertEqual(status, 200, body)


if __name__ == "__main__":
    unittest.main()
