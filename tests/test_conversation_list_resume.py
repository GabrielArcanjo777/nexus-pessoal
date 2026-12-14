"""B8 — listar conversas anteriores no painel e retomá-las.

Servidor HTTP efêmero em 127.0.0.1 (porta escolhida pelo sistema), workspace e
vault temporários, MockProvider. Nada sai da máquina. As rotas novas são
somente leitura: o teste confere que os bytes de agent.db, do WAL e de
events.jsonl não mudam depois dos GET.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.adapters import ManualProvider, MockProvider
from agent.context_core import ContextPort
from agent.dashboard import HTML, handler
from agent.gateway import Gateway, ProviderRegistry
from agent.storage import Storage


def contrato(nome: str) -> str:
    return (
        f"# AOP — {nome}\n\n"
        f"## Contexto\nProjeto temporário {nome} para listar e retomar conversas.\n\n"
        "## Responsabilidades\nAtuar como executor.\n"
        "### Limites\n- Não publicar sem aprovação.\n\n"
        "## Requisitos\n- Preservar o histórico da conversa.\n"
        "### Critérios de aceite\n- [ ] A conversa retomada leva o histórico.\n\n"
        "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
    )


class CapturingMockProvider(MockProvider):
    def __init__(self, reply="resposta simulada"):
        super().__init__(reply=reply)
        self.prompts = []

    def send(self, prompt, context):
        self.prompts.append(prompt)
        return super().send(prompt, context)


class ConversationListResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        for nome in ("Exemplo", "Outro"):
            pasta = self.vault / "02 - Projetos" / nome
            pasta.mkdir(parents=True)
            (pasta / "AOP.md").write_text(contrato(nome), encoding="utf-8")
        self.data = self.root / ".ai-agent"
        self.storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        self.core = ContextPort(self.storage, self.vault)
        self.core.sync()
        self.provider = CapturingMockProvider()
        registry = ProviderRegistry()
        registry.register(self.provider)
        registry.register(ManualProvider())
        self.registry = registry
        self.token = "csrf-b8"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(
            self.storage, self.vault, provider_registry=registry, csrf_token=self.token,
            allowed_providers={"mock", "manual"}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    # ------------------------------------------------------------ utilidades
    def _get(self, path):
        try:
            with urlopen(self.base + path, timeout=60) as response:
                return response.status, json.loads(response.read())
        except HTTPError as erro:
            return erro.code, json.loads(erro.read())

    def _post(self, path, payload):
        request = Request(self.base + path, data=json.dumps(payload).encode("utf-8"), method="POST",
                          headers={"Content-Type": "application/json", "Origin": self.base,
                                   "X-Nexus-CSRF": self.token})
        try:
            with urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read())
        except HTTPError as erro:
            return erro.code, json.loads(erro.read())

    def _turno(self, mensagem, conversation_id=None):
        """Prepara e envia um turno pelo painel, como a interface faz."""
        status, corpo = self._post("/api/prepare", {"project": "exemplo", "message": mensagem,
                                                     "max_tokens": 6000, "provider": "mock",
                                                     "conversation_id": conversation_id})
        self.assertEqual(status, 200, corpo)
        prepared = corpo["prepared"]
        status, enviado = self._post(f"/api/conversations/{prepared['conversation']}/turn", {
            "provider": "mock", "message": mensagem, "max_tokens": 6000, "prepared_id": prepared["id"]})
        self.assertEqual(status, 200, enviado)
        return prepared, enviado

    def _hashes(self):
        resultado = {}
        for nome in ("agent.db", "agent.db-wal", "events.jsonl"):
            caminho = self.data / nome
            resultado[nome] = hashlib.sha256(caminho.read_bytes()).hexdigest() if caminho.exists() else None
        return resultado

    # ----------------------------------------------------------- Gateway
    def test_gateway_lista_vazia(self):
        self.assertEqual(Gateway(self.core, self.registry).list_conversations(), [])

    def test_gateway_lista_filtra_ordena_e_resume_ultimo_turno(self):
        gateway = Gateway(self.core, self.registry)
        primeira = gateway.start_conversation("exemplo", "Primeira conversa")
        outra = gateway.start_conversation("outro", "Conversa do outro projeto")
        segunda = gateway.start_conversation("exemplo", "Segunda conversa")

        todas = gateway.list_conversations()
        self.assertEqual({c["id"] for c in todas}, {primeira["id"], outra["id"], segunda["id"]})
        do_exemplo = gateway.list_conversations("exemplo")
        self.assertEqual([c["id"] for c in do_exemplo], [segunda["id"], primeira["id"]])
        self.assertEqual([c["id"] for c in gateway.list_conversations("outro")], [outra["id"]])
        self.assertEqual(len(gateway.list_conversations("exemplo", limit=1)), 1)

        item = do_exemplo[0]
        for chave in ("id", "project", "goal", "status", "turn_count", "last_turn", "updated_at"):
            self.assertIn(chave, item)
        self.assertEqual(item["project"], "exemplo")
        self.assertEqual(item["status"], "open")
        self.assertEqual(item["turn_count"], 0)
        self.assertIsNone(item["last_turn"])

        with self.assertRaises(ValueError):
            gateway.list_conversations(limit=0)

    # ------------------------------------------------------------- painel
    def test_lista_vazia_pelo_painel(self):
        status, corpo = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200, corpo)
        self.assertEqual(corpo["conversations"], [])

    def test_filtro_por_projeto_pelo_painel(self):
        gateway = Gateway(self.core, self.registry)
        a = gateway.start_conversation("exemplo", "Conversa A")
        b = gateway.start_conversation("outro", "Conversa B")
        status, exemplo = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200, exemplo)
        self.assertEqual([c["id"] for c in exemplo["conversations"]], [a["id"]])
        status, outro = self._get("/api/conversations?project=outro")
        self.assertEqual([c["id"] for c in outro["conversations"]], [b["id"]])
        status, todas = self._get("/api/conversations")
        self.assertEqual(status, 200)
        self.assertEqual({c["id"] for c in todas["conversations"]}, {a["id"], b["id"]})

    def test_limite_invalido_e_conversa_inexistente(self):
        status, _ = self._get("/api/conversations?limit=0")
        self.assertEqual(status, 400)
        status, _ = self._get("/api/conversations?limit=abc")
        self.assertEqual(status, 400)
        status, corpo = self._get("/api/conversations/CONV-999")
        self.assertEqual(status, 404, corpo)

    def test_detalhe_traz_turnos_em_ordem_e_ultima_execucao(self):
        prepared, _ = self._turno("Primeira pergunta")
        conversa = prepared["conversation"]
        self._turno("Segunda pergunta", conversation_id=conversa)

        status, lista = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200)
        item = lista["conversations"][0]
        self.assertEqual(item["id"], conversa)
        self.assertEqual(item["turn_count"], 2)
        self.assertEqual(item["last_turn"]["index"], 2)
        self.assertEqual(item["last_turn"]["status"], "answered")

        status, detalhe = self._get(f"/api/conversations/{conversa}")
        self.assertEqual(status, 200, detalhe)
        self.assertEqual(detalhe["id"], conversa)
        self.assertEqual(detalhe["project"], "exemplo")
        self.assertEqual(detalhe["status"], "open")
        self.assertEqual([t["index"] for t in detalhe["turns"]], [1, 2])
        self.assertEqual([t["message"] for t in detalhe["turns"]], ["Primeira pergunta", "Segunda pergunta"])
        turno = detalhe["turns"][1]
        self.assertEqual(turno["status"], "answered")
        # O prompt completo pode ter centenas de KB: vai só uma prévia, com tamanho e digest.
        self.assertLessEqual(len(turno["prompt_sent"]), 1000)
        self.assertGreater(turno["prompt_sent_chars"], 0)
        self.assertIn("prompt_sent_truncated", turno)
        self.assertEqual(len(turno["context_digest"]), 16)
        execucao = turno["last_execution"]
        self.assertEqual(execucao["provider"], "mock")
        self.assertEqual(execucao["status"], "completed")
        self.assertEqual(execucao["response"], "resposta simulada")
        self.assertFalse(execucao["response_truncated"])

    def test_resposta_longa_e_truncada_no_detalhe(self):
        self.provider.reply = "x" * 30_000
        prepared, _ = self._turno("Pergunta com resposta longa")
        status, detalhe = self._get(f"/api/conversations/{prepared['conversation']}")
        self.assertEqual(status, 200)
        execucao = detalhe["turns"][0]["last_execution"]
        self.assertTrue(execucao["response_truncated"])
        self.assertEqual(execucao["response_chars"], 30_000)
        self.assertLessEqual(len(execucao["response"]), 8000)

    def test_retomar_conversa_da_lista_leva_historico_no_proximo_prepare(self):
        self._turno("Qual é o primeiro passo?")
        status, lista = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200)
        conversa = lista["conversations"][0]["id"]

        status, corpo = self._post("/api/prepare", {"project": "exemplo", "message": "E o segundo passo?",
                                                     "max_tokens": 6000, "provider": "mock",
                                                     "conversation_id": conversa})
        self.assertEqual(status, 200, corpo)
        prepared = corpo["prepared"]
        self.assertEqual(prepared["conversation"], conversa)
        self.assertTrue(prepared["history_resent"])
        self.assertIn("Pergunta: Qual é o primeiro passo?", prepared["prompt"])
        self.assertIn("Resposta: resposta simulada", prepared["prompt"])

    def test_prepare_com_conversation_id_nulo_abre_conversa_nova(self):
        # É o que o painel manda na primeira preparação (state.conversation_id = null).
        status, corpo = self._post("/api/prepare", {"project": "exemplo", "message": "Primeira vez",
                                                     "max_tokens": 6000, "provider": "mock",
                                                     "conversation_id": None})
        self.assertEqual(status, 200, corpo)
        self.assertTrue(corpo["prepared"]["conversation"].startswith("CONV-"))
        status, _ = self._post("/api/prepare", {"project": "exemplo", "message": "Tipo errado",
                                                "max_tokens": 6000, "provider": "mock",
                                                "conversation_id": 123})
        self.assertEqual(status, 400)

    def test_objetivo_longo_e_cortado_na_lista(self):
        Gateway(self.core, self.registry).start_conversation("exemplo", "y" * 5000)
        status, lista = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200)
        item = lista["conversations"][0]
        self.assertTrue(item["goal_truncated"])
        self.assertEqual(item["goal_chars"], 5000)
        self.assertLessEqual(len(item["goal"]), 300)

    def test_conversa_em_envio_aparece_com_status_sending(self):
        gateway = Gateway(self.core, self.registry)
        conversa = gateway.start_conversation("exemplo", "Envio que travou")
        self.assertIsNotNone(self.storage.claim(conversa["id"], "conversation", "open", "sending"))
        status, lista = self._get("/api/conversations?project=exemplo")
        self.assertEqual(status, 200)
        self.assertEqual(lista["conversations"][0]["status"], "sending")
        status, detalhe = self._get(f"/api/conversations/{conversa['id']}")
        self.assertEqual(detalhe["status"], "sending")

    def test_get_nao_altera_banco_nem_eventos(self):
        prepared, _ = self._turno("Pergunta para medir escrita")
        self.storage.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        antes = self._hashes()
        for rota in ("/api/conversations", "/api/conversations?project=exemplo",
                     f"/api/conversations/{prepared['conversation']}", "/api/conversations/CONV-999"):
            self._get(rota)
        self.assertEqual(self._hashes(), antes)

    def test_host_estranho_e_recusado_nas_rotas_novas(self):
        for rota in ("/api/conversations", "/api/conversations?project=exemplo", "/api/conversations/CONV-001"):
            with self.subTest(rota=rota):
                conexao = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
                try:
                    conexao.putrequest("GET", rota, skip_host=True)
                    conexao.putheader("Host", f"evil.example:{self.port}")
                    conexao.endheaders()
                    resposta = conexao.getresponse()
                    self.assertEqual(resposta.status, 403)
                    resposta.read()
                finally:
                    conexao.close()


class DashboardScriptTests(unittest.TestCase):
    """O JavaScript embutido compila e não aponta para ids inexistentes."""

    def _script(self) -> str:
        blocos = re.findall(r"<script>(.*?)</script>", HTML, re.S)
        self.assertEqual(len(blocos), 1)
        return blocos[0]

    def test_node_check_do_script(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node não está no PATH")
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "dashboard.js"
            arquivo.write_text(self._script(), encoding="utf-8")
            resultado = subprocess.run([node, "--check", str(arquivo)], capture_output=True, text=True)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)

    def test_todo_id_referenciado_existe(self):
        script = self._script()
        referenciados = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', script))
        # Ids estáticos do HTML e ids criados dinamicamente em strings do JS.
        existentes = set(re.findall(r'id=\\?"([A-Za-z0-9_-]+)\\?"', HTML))
        self.assertFalse(referenciados - existentes, sorted(referenciados - existentes))

    def test_ui_de_conversas_anteriores_presente(self):
        self.assertIn('id="conversation-list"', HTML)
        self.assertIn('id="conversation-history"', HTML)
        self.assertIn("/api/conversations?", HTML)
        self.assertIn("release-conversation", HTML)
        self.assertIn("envio em andamento ou interrompido", HTML.lower())


if __name__ == "__main__":
    unittest.main()
