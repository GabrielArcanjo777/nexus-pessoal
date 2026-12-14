"""Rotas HTTP da Central de Integrações no painel local.

Cobertura: catálogo, configuração, autorização, teste real (armazenamento local,
sem rede), execução de leitura, recusa de escrita sem aprovação, revogação,
orquestrador, catálogo de ferramentas e as proteções de origem/CSRF.
"""
from __future__ import annotations

import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.dashboard import handler
from tests.test_excellence_engine import Ambiente

TOKEN = "nexus-test-csrf-integrations"


class DashboardIntegrationsTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.token = TOKEN
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.core.storage, self.amb.vault, csrf_token=self.token),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.core.close()
        self.amb.close()

    # -- helpers ----------------------------------------------------------
    def get(self, path):
        with urlopen(self.base + path, timeout=20) as response:
            self.assertEqual(response.status, 200)
            return json.loads(response.read())

    def post(self, path, payload, token=None, origin=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Nexus-CSRF"] = token
        if origin is not None:
            headers["Origin"] = origin
        request = Request(self.base + path, data=json.dumps(payload).encode("utf-8"),
                          headers=headers, method="POST")
        with urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())

    def expect_error(self, path, payload, token=None, origin=None, status=400):
        try:
            self.post(path, payload, token=token, origin=origin)
        except HTTPError as error:
            self.assertEqual(error.code, status)
            return json.loads(error.read())
        raise AssertionError("a requição deveria ter falhado")

    def storage_root(self):
        # Subpasta do workspace: a pasta de dados (.ai-agent) é protegida.
        from pathlib import Path
        raiz = Path(self.core.storage.db_path).resolve().parent.parent / "armazenamento"
        raiz.mkdir(exist_ok=True)
        return raiz

    # -- leitura ----------------------------------------------------------
    def test_catalogo_mostra_estado_real_do_vault_e_integracoes(self):
        data = self.get("/api/integrations")
        self.assertEqual(data["owner"], "local")
        self.assertTrue(data["vault"]["available"])
        self.assertIn(data["vault"]["key_source"],
                      {"environment", "keyfile", "generated_keyfile"})
        provedores = {item["provider"]: item for item in data["integrations"]}
        self.assertIn("openai", provedores)
        self.assertIn("github", provedores)
        self.assertIn("chatgpt_export", provedores)
        # Nada foi configurado: o estado é o real, não uma lista fixa.
        self.assertEqual(provedores["openai"]["state"], "disconnected")
        self.assertFalse(provedores["openai"]["secret"]["configured"])
        self.assertTrue(provedores["openai"]["capabilities"])
        self.assertIn("chatgpt_export", provedores)
        self.assertFalse(provedores["chatgpt_export"]["authorized"])
        self.assertEqual(data["counts"]["total"], len(data["integrations"]))

    def test_detalhe_e_historico_da_integracao(self):
        detalhe = self.get("/api/integrations/openai")
        self.assertEqual(detalhe["provider"], "openai")
        self.assertEqual(detalhe["state_label"], "Desconectada")
        self.assertEqual(detalhe["history"], [])
        historico = self.get("/api/integrations/openai/history")
        self.assertEqual(historico["provider"], "openai")
        self.assertEqual(historico["history"], [])

    def test_integracao_desconhecida_retorna_404(self):
        try:
            self.get("/api/integrations/nao-existe")
        except HTTPError as error:
            self.assertEqual(error.code, 404)
            self.assertIn("desconhecida", json.loads(error.read())["error"])
            return
        raise AssertionError("deveria retornar 404")

    # -- escrita ----------------------------------------------------------
    def test_fluxo_completo_de_configurar_autorizar_testar_executar_e_revogar(self):
        raiz = str(self.storage_root())
        status, configurado = self.post(
            "/api/integrations/local_storage/configure",
            {"config": {"root": raiz}}, token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertEqual(configurado["state"], "pending_authorization")
        self.assertFalse(configurado["secret"]["configured"])

        status, autorizada = self.post("/api/integrations/local_storage/authorize",
                                       {}, token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertEqual(autorizada["state"], "connected")

        status, testada = self.post("/api/integrations/local_storage/test",
                                    {}, token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertEqual(testada["state"], "healthy")
        self.assertTrue(testada["test_result"]["ok"])
        self.assertTrue(testada["last_check_at"])

        status, leitura = self.post(
            "/api/integrations/local_storage/execute",
            {"operation": "list_files", "arguments": {}},
            token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertFalse(leitura["write"])
        self.assertIsInstance(leitura["data"], list)

        recusada = self.expect_error(
            "/api/integrations/local_storage/execute",
            {"operation": "write_file",
             "arguments": {"path": "x.txt", "content_base64": "b2k="}},
            token=self.token, origin=self.base, status=403)
        self.assertEqual(recusada["error"], "Operação de escrita exige aprovação humana explícita.")

        status, escrita = self.post(
            "/api/integrations/local_storage/execute",
            {"operation": "write_file", "approved": True,
             "arguments": {"path": "relatorios/x.txt", "content_base64": "b2k="}},
            token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertTrue(escrita["write"])
        self.assertEqual(len(escrita["data"]["sha256"]), 64)

        uso = self.get("/api/integrations/local_storage")
        self.assertEqual(uso["usage"]["calls"], 2)
        self.assertEqual(uso["usage"]["writes"], 1)
        self.assertTrue(uso["usage"]["reads"] >= 1)

        status, revogada = self.post("/api/integrations/local_storage/revoke",
                                     {"forget": False}, token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        # Sem credencial nesta integração, revogar devolve a estado de espera
        # de autorização — não de "funcionando" nem de erro.
        self.assertEqual(revogada["state"], "pending_authorization")
        self.assertFalse(revogada["authorized"])
        self.assertEqual(revogada["config"]["root"], raiz)

    def test_revogacao_de_integracao_com_credencial_volta_para_desconectada(self):
        status, configurada = self.post(
            "/api/integrations/openai/configure",
            {"config": {}, "secret": "sk-ficticio-00000000"},
            token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertEqual(configurada["state"], "pending_authorization")
        self.assertTrue(configurada["secret"]["configured"])
        self.post("/api/integrations/openai/authorize", {},
                  token=self.token, origin=self.base)
        status, revogada = self.post("/api/integrations/openai/revoke", {},
                                     token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertEqual(revogada["state"], "disconnected")
        self.assertFalse(revogada["secret"]["configured"])
        eventos = [item for item in self.get("/api/integrations/openai/history")["history"]
                   if item["event"] == "integration_revoked"]
        self.assertTrue(eventos)

    def test_grant_de_projeto_bloqueia_execucao_de_outro_projeto(self):
        raiz = str(self.storage_root())
        self.post("/api/integrations/local_storage/configure",
                  {"config": {"root": raiz}}, token=self.token, origin=self.base)
        self.post("/api/integrations/local_storage/authorize", {},
                  token=self.token, origin=self.base)
        self.post("/api/integrations/local_storage/test", {},
                  token=self.token, origin=self.base)
        self.post("/api/integrations/local_storage/grant",
                  {"projects": ["projeto-a"]}, token=self.token, origin=self.base)
        self.post("/api/integrations/local_storage/execute",
                  {"operation": "list_files", "arguments": {}, "project": "projeto-a"},
                  token=self.token, origin=self.base)
        recusada = self.expect_error(
            "/api/integrations/local_storage/execute",
            {"operation": "list_files", "arguments": {}, "project": "projeto-b"},
            token=self.token, origin=self.base, status=403)
        self.assertIn("projeto", recusada["error"])

    def test_configuracao_com_campo_invalido_e_recusada_com_400(self):
        erro = self.expect_error(
            "/api/integrations/openai/configure",
            {"config": {"nao_existe": 1}}, token=self.token, origin=self.base, status=400)
        self.assertIn("não reconhecido", erro["error"])

    # -- orquestrador e ferramentas ---------------------------------------
    def test_orquestrador_seleciona_e_mostra_bloqueio_com_motivo(self):
        plano = self.get("/api/integrations/plan?objective=" +
                         "resuma%20meu%20texto")
        self.assertTrue(plano["automatic_selection"])
        self.assertGreaterEqual(plano["blocked"], 1)
        self.assertTrue(all(step["status"] == "blocked" for step in plano["steps"]))

        status, plano_post = self.post("/api/integrations/plan",
                                       {"objective": "analise de segurança do repositório"},
                                       token=self.token, origin=self.base)
        self.assertEqual(status, 200)
        self.assertIn("security", plano_post["capabilities"])

    # -- proteções --------------------------------------------------------
    def test_sem_csrf_a_escrita_e_bloqueada(self):
        erro = self.expect_error("/api/integrations/local_storage/authorize", {},
                                 token=None, origin=self.base, status=403)
        self.assertIn("não autorizada", erro["error"])

    def test_origem_externa_e_bloqueada(self):
        erro = self.expect_error("/api/integrations/local_storage/authorize", {},
                                 token=self.token, origin="http://evil.test",
                                 status=403)
        self.assertIn("não autorizada", erro["error"])

    def test_pagina_declara_a_area_de_integracoes(self):
        with urlopen(self.base + "/", timeout=10) as response:
            html = response.read().decode("utf-8")
        self.assertIn('data-view="integrations"', html)
        self.assertIn('id="view-integrations"', html)
        self.assertIn(">Integrações</button>", html)
        self.assertIn('id="integration-list"', html)


if __name__ == "__main__":
    unittest.main()
