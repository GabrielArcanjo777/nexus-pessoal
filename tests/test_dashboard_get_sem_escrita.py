"""B2 no painel: GET de leitura não escreve no banco nem no event log.

Mede o sha256 de agent.db, agent.db-wal e events.jsonl antes e depois de cada
GET, com checkpoint do WAL antes da medição e cache de vetores frio (o pior
caso: a primeira leitura depois de um sync).
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from agent.adapters import MockProvider
from agent.context_core import ContextPort
from agent.dashboard import handler
from agent.gateway import ProviderRegistry
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n## Contexto\nProjeto para medir leitura.\n\n"
    "## Responsabilidades\nExecutor.\n### Limites\n- Não publicar.\n\n"
    "## Requisitos\n- Ler sem escrever.\n### Critérios de aceite\n- [ ] Hash igual.\n\n"
    "## Supervisão humana (HITL)\n- Aprovar publicação.\n"
)


class DashboardGetSemEscritaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.vault = root / "vault"
        (self.vault / "02 - Projetos" / "Exemplo").mkdir(parents=True)
        (self.vault / "02 - Projetos" / "Exemplo" / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        self.data = root / ".ai-agent"
        self.storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        ContextPort(self.storage, self.vault).sync()
        with self.storage.connection:
            self.storage.connection.execute("DELETE FROM vectors")  # cache frio
        registry = ProviderRegistry()
        registry.register(MockProvider())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(
            self.storage, self.vault, provider_registry=registry, csrf_token="t", allowed_providers={"mock"}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    def _hashes(self):
        self.storage.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        # O -shm é o índice de memória compartilhada do WAL: muda em qualquer leitura e não guarda dado.
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.data.iterdir()) if p.is_file() and not p.name.endswith("-shm")}

    def test_rotas_de_leitura_nao_alteram_banco_nem_log(self):
        consulta = urllib.parse.urlencode({"project": "exemplo", "goal": "Revisar o contrato", "max_tokens": 3000})
        rotas = [f"/api/plan?{consulta}", f"/api/compile?{consulta}", "/api/search?q=contrato&project=exemplo",
                 "/graph?project=exemplo", "/api/graph", "/api/state", "/api/status", "/api/conversations"]
        for rota in rotas:
            with self.subTest(rota=rota):
                antes = self._hashes()
                with urlopen(self.base + rota, timeout=120) as resposta:
                    self.assertEqual(resposta.status, 200)
                    resposta.read()
                self.assertEqual(self._hashes(), antes, f"{rota} escreveu no workspace")

    def test_grafo_por_projeto_pela_rota(self):
        with urlopen(self.base + "/api/graph?project=exemplo", timeout=60) as resposta:
            grafo = json.loads(resposta.read())
        self.assertEqual(grafo["project"], "exemplo")
        self.assertTrue(all(n["group"] != "project" or n.get("slug") == "exemplo" for n in grafo["nodes"]))


if __name__ == "__main__":
    unittest.main()
