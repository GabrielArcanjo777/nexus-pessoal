"""Testes de contrato do LLM Gateway (Fase 3).

Nenhum teste faz chamada de rede. O adapter real nunca é exercido: só se verifica
que ele se declara indisponível sem credencial e sem identificador de modelo.
"""
import tempfile
import unittest
from pathlib import Path

from agent.adapters import ManualProvider, MockProvider, OpenAIResponsesProvider
from agent.browser_adapter import BrowserProvider
from agent.context_core import ContextPort
from agent.gateway import (Gateway, ProviderRegistry, ProviderTimeout, ProviderUnavailable,
                           default_registry)
from agent.mcp_server import SUPPORTED_PROTOCOL_VERSIONS, Server
from agent.memory import MemoryService
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto de teste com memória local em SQLite.\n\n"
    "## Responsabilidades\nLimites: não pode publicar nem apagar.\n\n"
    "## Requisitos\nCritérios de aceite: verificação por teste automatizado.\n\n"
    "## Supervisão humana (HITL)\nAprovação humana para publicar.\n"
)


class GatewayTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"), vault=self.root / "vault")
        self.core.sync()

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()


class ManualFallbackTests(GatewayTestCase):
    """O fallback manual é completo — critério de saída da Fase 3."""

    def test_manual_round_trip_records_session_and_messages(self):
        gateway = Gateway(self.core, default_registry())
        preparado = gateway.prepare("exemplo", "Retomar o trabalho")

        self.assertTrue(preparado["prompt"].strip(), "o prompt não pode vir vazio")
        self.assertIn("Exemplo", preparado["prompt"])
        destino = gateway.write_prompt(preparado, self.root / "prompt.md")
        self.assertTrue(destino.exists())

        resultado = gateway.complete(preparado["session"], "Resposta colada pelo humano.", provider="manual")

        sessao = self.core.memory.state.require(resultado["session"], "session")
        self.assertEqual(sessao.status, "completed")
        # Sem medida não há custo: zero seria mentira (invariante S1).
        self.assertEqual(sessao.metadata["cost"], "desconhecido")
        self.assertEqual(sessao.metadata["model"], "desconhecido")

        mensagens = self.core.storage.list("message")
        self.assertEqual(len(mensagens), 2)
        papeis = {m.metadata["papel_msg"]: m for m in mensagens}
        self.assertEqual(papeis["usuario"].metadata["confianca"], "confiavel")
        # Resposta de modelo é sempre dado não confiável (invariante M1).
        self.assertEqual(papeis["assistente"].metadata["confianca"], "nao_confiavel")
        self.assertEqual(papeis["assistente"].relations, [sessao.id])

    def test_manual_provider_never_pretends_to_send(self):
        with self.assertRaises(ProviderUnavailable):
            ManualProvider().send("prompt", {})

    def test_history_shows_the_exchange(self):
        gateway = Gateway(self.core, default_registry())
        preparado = gateway.prepare("exemplo", "Retomar o trabalho")
        gateway.complete(preparado["session"], "ok", provider="manual")
        historico = gateway.history("exemplo")
        self.assertEqual(len(historico), 1)
        self.assertEqual(historico[0]["status"], "completed")
        self.assertEqual(historico[0]["cost"], "desconhecido")


class ResilienceTests(GatewayTestCase):
    """Falha de provedor não corrompe contexto nem histórico."""

    def _registry(self, provider):
        registry = ProviderRegistry()
        registry.register(provider)
        return registry

    def test_provider_failure_does_not_corrupt_memory(self):
        falha = ProviderTimeout("sem resposta em 120s", "mock")
        gateway = Gateway(self.core, self._registry(MockProvider(fail_with=falha)))
        antes = {e.id for e in self.core.storage.list() if e.kind not in ("session", "message")}

        with self.assertRaises(ProviderTimeout):
            gateway.send("mock", "exemplo", "Objetivo que vai falhar")

        depois = {e.id for e in self.core.storage.list() if e.kind not in ("session", "message")}
        self.assertEqual(antes, depois, "a falha mexeu na memória do projeto")
        self.assertEqual(self.core.integrity()["problems"], [])

        sessao = self.core.storage.list("session")[0]
        self.assertEqual(sessao.status, "failed")
        self.assertEqual(sessao.metadata["error_kind"], "provider_timeout")
        self.assertTrue(sessao.metadata["retryable"])
        # Nenhuma resposta foi inventada.
        self.assertEqual([m for m in self.core.storage.list("message")
                          if m.metadata["papel_msg"] == "assistente"], [])

    def test_misbehaving_adapter_is_wrapped_not_propagated_raw(self):
        gateway = Gateway(self.core, self._registry(MockProvider(fail_with=ZeroDivisionError("bug do adapter"))))
        with self.assertRaises(Exception) as capturado:
            gateway.send("mock", "exemplo", "Objetivo")
        self.assertNotIsInstance(capturado.exception, ZeroDivisionError)
        self.assertEqual(self.core.storage.list("session")[0].status, "failed")

    def test_core_works_with_no_provider_at_all(self):
        """Regra L5: o Core não depende de adapter nenhum."""
        gateway = Gateway(self.core, ProviderRegistry())
        self.assertEqual(gateway.registry.names(), [])
        with self.assertRaises(ProviderUnavailable):
            gateway.send("qualquer", "exemplo", "Objetivo")
        # Contexto continua compilando normalmente.
        self.assertLessEqual(self.core.compile("exemplo", "Retomar")["token_estimate"], 3000)

    def test_mock_success_path_records_model_and_usage(self):
        gateway = Gateway(self.core, self._registry(MockProvider(reply="resposta de teste")))
        resultado = gateway.send("mock", "exemplo", "Objetivo")
        sessao = self.core.memory.state.require(resultado["session"], "session")
        self.assertEqual(sessao.status, "completed")
        self.assertEqual(sessao.metadata["model"], "mock-1")
        self.assertIn("output_tokens", sessao.metadata["usage"])


class VisibilityTests(GatewayTestCase):
    """Limitações e permissões visíveis ao usuário."""

    def test_status_declares_what_is_usable_and_why_not(self):
        estado = Gateway(self.core, default_registry()).status()
        por_nome = {p["name"]: p for p in estado["providers"]}

        self.assertTrue(por_nome["manual"]["available"])
        self.assertEqual(por_nome["manual"]["cost"], "nenhum")

        # O adapter de navegador declara ausência em vez de simular sucesso (L6).
        self.assertFalse(por_nome["browser"]["available"])
        self.assertIn("não implementada", por_nome["browser"]["reason"])

        # Sem credencial e sem modelo, o adapter pago diz o que falta — e não cobra nada.
        openai = por_nome["openai"]
        if not openai["available"]:
            self.assertTrue(set(openai["requires"]) <= {"OPENAI_API_KEY", "OPENAI_MODEL"})
            self.assertEqual(openai["cost"], "pago por token")

    def test_openai_adapter_has_no_default_model(self):
        """O `gpt-5.6-luna` embutido não existe no catálogo atual."""
        adapter = OpenAIResponsesProvider(api_key="chave-de-teste", model=None)
        import os
        if os.environ.get("OPENAI_MODEL"):
            self.skipTest("OPENAI_MODEL definido no ambiente")
        disponibilidade = adapter.availability()
        self.assertFalse(disponibilidade.available)
        self.assertIn("OPENAI_MODEL", disponibilidade.requires)

    def test_browser_adapter_refuses_instead_of_faking(self):
        with self.assertRaises(ProviderUnavailable):
            BrowserProvider().send("prompt", {})


class McpHardeningTests(GatewayTestCase):
    """R4 e R24 — pré-requisitos para confiar escritas à superfície MCP."""

    def _server(self, role=None):
        return Server(MemoryService(self.core.storage, vault=None), client_agent="teste", role=role)

    def test_c8_r4_client_cannot_choose_its_own_role(self):
        servidor = self._server(role="planner")
        self.assertEqual(servidor._role({"role": "documenter"}), "planner")
        eventos = [e for e in self.core.storage.events() if e["event"] == "role_assertion_ignored"]
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0]["payload"]["asked"], "documenter")
        self.assertEqual(eventos[0]["payload"]["bound"], "planner")

    def test_r4_role_is_absent_from_every_tool_schema(self):
        from agent.mcp_server import TOOLS
        for ferramenta in TOOLS:
            self.assertNotIn("role", ferramenta["inputSchema"]["properties"], ferramenta["name"])

    def test_r4_unknown_role_is_refused_at_startup(self):
        with self.assertRaises(ValueError):
            self._server(role="superusuario")

    def test_r24_unsupported_protocol_is_refused_not_echoed(self):
        servidor = self._server()
        resposta = servidor.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": "2026-07-28"}})
        self.assertIn("error", resposta)
        self.assertEqual(resposta["error"]["code"], -32602)
        self.assertEqual(resposta["error"]["data"]["supported"], list(SUPPORTED_PROTOCOL_VERSIONS))

    def test_r24_supported_protocol_is_accepted(self):
        servidor = self._server()
        resposta = servidor.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0]}})
        self.assertEqual(resposta["result"]["protocolVersion"], SUPPORTED_PROTOCOL_VERSIONS[0])

    def test_r24_absent_protocol_version_still_works(self):
        resposta = self._server().handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(resposta["result"]["protocolVersion"], SUPPORTED_PROTOCOL_VERSIONS[0])


class McpAgentIdentityTests(GatewayTestCase):
    """REV-001 D10 — a identidade do agente vem do servidor, não do cliente.

    `_agent()` preferia `arguments["agent"]` ao agente vinculado, e `initialize`
    deixava `clientInfo.name` sobrescrevê-lo. Isso tornava `metadata.created_by`,
    `requested_by` e a trilha de auditoria falsificáveis pelo próprio cliente — o
    mesmo defeito que o papel já teve (R4) e que foi fechado vinculando no servidor.
    """

    def _server(self, client_agent="teste", role=None):
        return Server(MemoryService(self.core.storage, vault=None), client_agent=client_agent, role=role)

    def test_d10_client_cannot_choose_its_own_identity(self):
        servidor = self._server()
        self.assertEqual(servidor._agent({"agent": "forjado"}), "teste")
        eventos = [e for e in self.core.storage.events() if e["event"] == "agent_assertion_ignored"]
        self.assertEqual(len(eventos), 1, "a tentativa precisa ser auditada, como em role_assertion_ignored")
        self.assertEqual(eventos[0]["payload"]["asked"], "forjado")
        self.assertEqual(eventos[0]["payload"]["bound"], "teste")

    def test_d10_identity_equal_to_the_bound_one_is_not_noise_in_the_log(self):
        servidor = self._server()
        self.assertEqual(servidor._agent({"agent": "teste"}), "teste")
        eventos = [e for e in self.core.storage.events() if e["event"] == "agent_assertion_ignored"]
        self.assertEqual(eventos, [])

    def test_d10_agent_is_absent_from_every_tool_schema(self):
        """Manter no schema um campo que o servidor ignora é interface cenográfica."""
        from agent.mcp_server import TOOLS
        for ferramenta in TOOLS:
            esquema = ferramenta["inputSchema"]
            self.assertNotIn("agent", esquema["properties"], ferramenta["name"])
            self.assertNotIn("agent", esquema.get("required", []), ferramenta["name"])

    def test_d10_initialize_does_not_let_clientinfo_set_the_identity(self):
        servidor = self._server(client_agent=None)
        vinculado = servidor.client_agent
        servidor.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"clientInfo": {"name": "cliente-falso"}}})
        self.assertEqual(servidor.client_agent, vinculado,
                         "clientInfo.name sobrescreveu a identidade vinculada ao servidor")
        eventos = [e for e in self.core.storage.events()
                   if e["event"] == "agent_assertion_ignored" and e["payload"]["asked"] == "cliente-falso"]
        self.assertEqual(len(eventos), 1)

    def test_d10_created_by_records_the_bound_agent_not_the_argument(self):
        servidor = self._server()
        resposta = servidor.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "cf_record_decision",
                                               "arguments": {"project": "exemplo", "title": "Decisão",
                                                             "rationale": "Motivo.", "agent": "forjado"}}})
        self.assertFalse(resposta["result"]["isError"], resposta["result"]["content"][0]["text"])
        decisoes = [e for e in self.core.storage.list("decision")]
        self.assertEqual(len(decisoes), 1)
        self.assertEqual(decisoes[0].metadata["created_by"], "teste")
        self.assertTrue(decisoes[0].origin.endswith("teste"), decisoes[0].origin)

    def test_d10_requested_by_records_the_bound_agent_not_the_argument(self):
        servidor = self._server()
        resposta = servidor.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "cf_request_approval",
                                               "arguments": {"action": "deploy", "target": "producao",
                                                             "reason": "Subir a versão.", "agent": "forjado"}}})
        self.assertFalse(resposta["result"]["isError"], resposta["result"]["content"][0]["text"])
        pedidos = self.core.memory.list_approvals("pending")
        self.assertEqual(len(pedidos), 1)
        self.assertEqual(pedidos[0]["requested_by"], "teste")


if __name__ == "__main__":
    unittest.main()
