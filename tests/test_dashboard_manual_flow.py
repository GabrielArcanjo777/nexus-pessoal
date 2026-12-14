"""Fallback manual pelo dashboard e leitura sem escrita de esquema.

Servidor HTTP efêmero em 127.0.0.1, porta escolhida pelo sistema, encerrado no
tearDown. Workspace e vault temporários; nada sai da máquina.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.adapters import ManualProvider, MockProvider
from agent.dashboard import handler
from agent.gateway import ProviderRegistry
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto temporário para o fallback manual.\n\n"
    "## Responsabilidades\nAtuar como executor.\n"
    "### Limites\n- Não publicar sem aprovação.\n\n"
    "## Requisitos\n- Registrar a resposta colada.\n"
    "### Critérios de aceite\n- [ ] A resposta fica ligada ao pacote revisado.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
)


class DashboardManualFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        pasta = self.vault / "02 - Projetos" / "Exemplo"
        pasta.mkdir(parents=True)
        (pasta / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.storage = Storage(data / "agent.db", data / "events.jsonl")
        from agent.context_core import ContextPort
        ContextPort(self.storage, self.vault).sync()
        self.mock = MockProvider(reply="não deveria ser chamado")
        registry = ProviderRegistry()
        registry.register(ManualProvider())
        registry.register(self.mock)
        self.token = "csrf-manual"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(
            self.storage, self.vault, provider_registry=registry, csrf_token=self.token,
            allowed_providers={"manual", "mock"}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    def _post(self, path, payload):
        request = Request(self.base + path, data=json.dumps(payload).encode("utf-8"), method="POST",
                          headers={"Content-Type": "application/json", "Origin": self.base,
                                   "X-Nexus-CSRF": self.token})
        try:
            with urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read())
        except HTTPError as erro:
            return erro.code, json.loads(erro.read())

    def _get(self, path):
        with urlopen(self.base + path, timeout=60) as response:
            return response.status, json.loads(response.read())

    def _preparar_manual(self, mensagem):
        status, corpo = self._post("/api/prepare", {"project": "exemplo", "message": mensagem,
                                                     "max_tokens": 6000, "provider": "manual"})
        self.assertEqual(status, 200, corpo)
        return corpo["prepared"]

    def test_prepare_manual_e_registro_da_resposta_colada(self):
        mensagem = "Revisar a exportação"
        prepared = self._preparar_manual(mensagem)
        self.assertEqual(prepared["provider"], "manual")
        self.assertIn("Pacote de contexto", prepared["prompt"])

        status, corpo = self._post(f"/api/conversations/{prepared['conversation']}/manual-response", {
            "prepared_id": prepared["id"], "message": mensagem, "max_tokens": 6000,
            "response": "Resposta trazida do outro assistente.", "model": "modelo-que-o-usuario-usou"})
        self.assertEqual(status, 200, corpo)
        self.assertEqual(corpo["turn"]["status"], "answered")
        self.assertEqual(corpo["turn"]["prepared_id"], prepared["id"])
        self.assertEqual(corpo["execution"]["provider"], "manual")
        self.assertEqual(corpo["execution"]["model"], "modelo-que-o-usuario-usou")
        self.assertEqual(corpo["execution"]["response"], "Resposta trazida do outro assistente.")
        self.assertEqual(self.mock.calls, 0)

        repetido, _ = self._post(f"/api/conversations/{prepared['conversation']}/manual-response", {
            "prepared_id": prepared["id"], "message": mensagem, "max_tokens": 6000, "response": "de novo"})
        self.assertEqual(repetido, 400)

    def test_pacote_manual_nao_passa_pelo_envio_automatico(self):
        mensagem = "Revisar"
        prepared = self._preparar_manual(mensagem)
        status, _ = self._post(f"/api/conversations/{prepared['conversation']}/turn", {
            "provider": "manual", "message": mensagem, "max_tokens": 6000, "prepared_id": prepared["id"]})
        self.assertEqual(status, 409)

    def test_resposta_manual_exige_texto_e_pacote(self):
        prepared = self._preparar_manual("Revisar")
        vazio, _ = self._post(f"/api/conversations/{prepared['conversation']}/manual-response", {
            "prepared_id": prepared["id"], "message": "Revisar", "max_tokens": 6000, "response": "  "})
        self.assertEqual(vazio, 400)
        sem_pacote, _ = self._post(f"/api/conversations/{prepared['conversation']}/manual-response", {
            "message": "Revisar", "max_tokens": 6000, "response": "texto"})
        self.assertEqual(sem_pacote, 400)

    def test_resposta_manual_exige_csrf(self):
        prepared = self._preparar_manual("Revisar")
        request = Request(self.base + f"/api/conversations/{prepared['conversation']}/manual-response",
                          data=json.dumps({"prepared_id": prepared["id"], "message": "Revisar",
                                           "max_tokens": 6000, "response": "x"}).encode("utf-8"),
                          method="POST", headers={"Content-Type": "application/json", "Origin": self.base})
        with self.assertRaises(HTTPError) as erro:
            urlopen(request, timeout=10)
        self.assertEqual(erro.exception.code, 403)

    def test_get_status_nao_altera_o_esquema_do_banco(self):
        status, _ = self._get("/api/status")
        self.assertEqual(status, 200)
        tabelas = {r[0] for r in sqlite3.connect(self.storage.db_path).execute(
            "select name from sqlite_master where type='table'")}
        self.assertNotIn("nexus_learning_records", tabelas)


if __name__ == "__main__":
    unittest.main()
