"""B1 — o painel só responde GET para o próprio endereço local (anti DNS rebinding).

Uma página externa pode fazer o próprio domínio resolver para 127.0.0.1 e ler
as respostas como se fossem da mesma origem. O navegador então manda
`Host: <domínio do atacante>`. Antes desta correção o `do_GET` não conferia o
`Host`: a página lia `/` (que traz o token CSRF) e as rotas `/api/*`, que
devolvem memória, estado e aprovações. O POST já conferia Host e Origin.
"""
from __future__ import annotations

import http.client
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent.dashboard import handler
from agent.gateway import ProviderRegistry
from agent.adapters import MockProvider
from agent.storage import Storage

ROTAS = ("/", "/api/state", "/api/projects", "/api/integrity", "/api/approvals", "/api/status",
         "/api/search?q=x", "/graph", "/assets/nexus-mountain.jpg")


class HostGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        data = Path(self.tmp.name) / ".ai-agent"
        self.storage = Storage(data / "agent.db", data / "events.jsonl")
        registry = ProviderRegistry()
        registry.register(MockProvider())
        self.token = "token-que-nao-pode-vazar"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(
            self.storage, None, provider_registry=registry, csrf_token=self.token, allowed_providers={"mock"}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    def _get(self, rota: str, host: str | None) -> tuple[int, bytes]:
        conexao = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conexao.putrequest("GET", rota, skip_host=True)
            if host is not None:
                conexao.putheader("Host", host)
            conexao.endheaders()
            resposta = conexao.getresponse()
            return resposta.status, resposta.read()
        finally:
            conexao.close()

    def test_host_estranho_e_recusado_em_todas_as_rotas(self):
        for rota in ROTAS:
            with self.subTest(rota=rota):
                status, corpo = self._get(rota, f"evil.example:{self.port}")
                self.assertEqual(status, 403)
                self.assertNotIn(self.token.encode(), corpo)

    def test_sem_host_e_recusado(self):
        status, corpo = self._get("/", None)
        self.assertEqual(status, 403)
        self.assertNotIn(self.token.encode(), corpo)

    def test_host_local_continua_funcionando(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            with self.subTest(host=host):
                status, corpo = self._get("/", host)
                self.assertEqual(status, 200)
                self.assertIn(self.token.encode(), corpo)
                status, _ = self._get("/api/state", host)
                self.assertEqual(status, 200)

    def test_porta_diferente_no_host_e_recusada(self):
        status, _ = self._get("/api/state", f"127.0.0.1:{self.port + 1}")
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
