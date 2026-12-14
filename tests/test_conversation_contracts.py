"""Etapa 5A.2 — contratos de conversa do Provider Gateway.

§3.3 do plano mestre: "conversa pertence a um projeto e contém turnos; cada
turno registra o contexto enviado e uma ou mais execuções (uma por
provedor/modelo). Quando o provedor não retoma conversas, o NEXUS reenvia o
histórico necessário, dentro do orçamento de tokens."

Hoje o gateway tem sessão e mensagem, mas não tem conversa de vários turnos nem
continuidade. Estes testes definem o contrato que falta, e foram commitados
falhando antes da implementação.

Os campos de uso e avaliação da §3.12 entram agora, de propósito: acrescentá-los
depois exigiria migração de dados reais.
"""
import tempfile
import unittest
from pathlib import Path

from agent.context_core import ContextPort
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nRuntime local de memória em SQLite.\n\n"
    "## Responsabilidades\n### Limites\n- Limite: não pode publicar.\n\n"
    "## Requisitos\n### Critérios de aceite\n- [ ] A sincronização é idempotente.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana para publicar.\n"
)


class ConversationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"), vault=self.root / "vault")
        self.core.sync()
        from agent.adapters import MockProvider
        from agent.gateway import Gateway, ProviderRegistry
        registro = ProviderRegistry()
        registro.register(MockProvider(reply="Resposta suficientemente longa do duplo de teste."))
        self.gateway = Gateway(self.core, registro)

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()


class ConversationStructureTests(ConversationCase):
    """Conversa pertence a um projeto e contém turnos."""

    def test_conversation_belongs_to_a_project(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        self.assertEqual(conversa["project"], "exemplo")
        self.assertTrue(conversa["id"].startswith("CONV-"))
        self.assertEqual(conversa["status"], "open")
        self.assertEqual(conversa["turns"], 0)

    def test_turns_accumulate_in_order_within_one_conversation(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        primeiro = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        segundo = self.gateway.send_turn(conversa["id"], "mock", "E agora?")
        self.assertEqual(primeiro["index"], 1)
        self.assertEqual(segundo["index"], 2)
        turnos = self.gateway.conversation(conversa["id"])["turns"]
        self.assertEqual([t["index"] for t in turnos], [1, 2])

    def test_a_turn_records_the_context_it_sent(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        turno = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        self.assertIn("context_tokens", turno)
        self.assertTrue(turno["context_digest"], "o turno precisa registrar o contexto enviado")

    def test_one_execution_per_provider_model(self):
        """§3.3: um turno pode ter mais de uma execução, uma por provedor/modelo."""
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        turno = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        execucoes = self.gateway.executions(turno["id"])
        self.assertEqual(len(execucoes), 1)
        self.assertEqual(execucoes[0]["provider"], "mock")
        self.assertEqual(execucoes[0]["model"], "mock-1")

    def test_conversation_survives_a_restart(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        self.core.close()

        reaberto = ContextPort(Storage(self.root / ".ai-agent" / "agent.db",
                                       self.root / ".ai-agent" / "events.jsonl"))
        try:
            from agent.gateway import Gateway, ProviderRegistry
            recuperada = Gateway(reaberto, ProviderRegistry()).conversation(conversa["id"])
            self.assertEqual(len(recuperada["turns"]), 1)
        finally:
            reaberto.close()
        self.core = reaberto


class UsageAndEvaluationFieldsTests(ConversationCase):
    """§3.12: uso e avaliação entram no contrato agora, não por migração depois."""

    def test_execution_carries_the_usage_fields(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        turno = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        execucao = self.gateway.executions(turno["id"])[0]
        for campo in ("provider", "model", "tokens_estimated", "tokens_actual",
                      "duration_ms", "cost", "started_at", "finished_at", "status"):
            self.assertIn(campo, execucao, f"campo de uso ausente: {campo}")

    def test_cost_without_measurement_is_unknown_never_zero(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        turno = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        execucao = self.gateway.executions(turno["id"])[0]
        self.assertEqual(execucao["cost"], "desconhecido")
        self.assertNotEqual(execucao["cost"], 0)

    def test_evaluation_fields_exist_and_start_empty(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        turno = self.gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        execucao = self.gateway.executions(turno["id"])[0]
        self.assertIsNone(execucao["evaluation"])
        self.assertIsNone(execucao["evaluation_method"])


class ConnectionStateTests(ConversationCase):
    """Os dez estados de conexão que a §3.3 enumera."""

    def test_every_state_from_the_plan_exists(self):
        from agent.gateway import ConnectionState
        esperados = {"PLANNED", "UNAVAILABLE", "NOT_CONFIGURED", "CONNECTING", "READY",
                     "BUSY", "SESSION_EXPIRED", "RATE_LIMITED", "ERROR", "BLOCKED"}
        self.assertEqual({e.name for e in ConnectionState}, esperados)

    def test_providers_report_a_state_not_just_a_boolean(self):
        from agent.gateway import ConnectionState, default_registry
        from agent.gateway import Gateway
        estado = Gateway(self.core, default_registry()).status()
        por_nome = {p["name"]: p for p in estado["providers"]}
        self.assertEqual(por_nome["manual"]["state"], ConnectionState.READY.name)
        # O adaptador de navegador é uma via que o plano marca como a investigar.
        self.assertIn(por_nome["browser"]["state"],
                      {ConnectionState.BLOCKED.name, ConnectionState.PLANNED.name,
                       ConnectionState.UNAVAILABLE.name})
        # Sem credencial, o adaptador pago não é "indisponível": é não configurado.
        if not por_nome["openai"]["available"]:
            self.assertEqual(por_nome["openai"]["state"], ConnectionState.NOT_CONFIGURED.name)


class StreamingEventTests(ConversationCase):
    """Eventos de streaming, e resposta parcial preservada em falha."""

    def test_stream_events_are_ordered_and_typed(self):
        from agent.gateway import StreamEvent
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        eventos = list(self.gateway.stream_turn(conversa["id"], "mock", "Qual é o estado?"))
        tipos = [e.type for e in eventos]
        self.assertEqual(tipos[0], StreamEvent.STARTED)
        self.assertEqual(tipos[-1], StreamEvent.COMPLETED)
        self.assertIn(StreamEvent.DELTA, tipos)

    def test_partial_response_is_kept_and_marked_incomplete(self):
        """§3.3: resposta parcial é salva e marcada como incompleta."""
        from agent.adapters import MockProvider
        from agent.gateway import Gateway, ProviderRegistry, ProviderTimeout
        registro = ProviderRegistry()
        registro.register(MockProvider(fail_with=ProviderTimeout("cortou no meio", "mock"),
                                       partial="metade da resposta chegou"))
        gateway = Gateway(self.core, registro)
        conversa = gateway.start_conversation("exemplo", "Corrigir a sincronização")
        with self.assertRaises(ProviderTimeout):
            gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        execucao = gateway.executions(gateway.conversation(conversa["id"])["turns"][0]["id"])[0]
        self.assertEqual(execucao["status"], "incomplete")
        self.assertIn("metade da resposta", execucao["partial"])
        self.assertEqual(self.core.integrity()["problems"], [])


class ContinuityTests(ConversationCase):
    """Provedor sem retomada: o NEXUS reenvia o histórico, dentro do orçamento."""

    def test_history_is_resent_when_the_provider_does_not_resume(self):
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        self.gateway.send_turn(conversa["id"], "mock", "Primeira pergunta")
        segundo = self.gateway.send_turn(conversa["id"], "mock", "Segunda pergunta")
        self.assertTrue(segundo["history_resent"],
                        "o mock não retoma conversa, então o histórico tinha de ser reenviado")
        self.assertIn("Primeira pergunta", segundo["prompt_sent"])

    def test_history_respects_the_token_budget(self):
        from agent.compiler import ContextoObrigatorioNaoCabe
        conversa = self.gateway.start_conversation("exemplo", "Corrigir a sincronização")
        for n in range(3):
            self.gateway.send_turn(conversa["id"], "mock", f"Pergunta {n} " + ("palavra " * 200))
        try:
            turno = self.gateway.send_turn(conversa["id"], "mock", "Última", max_tokens=1200)
        except ContextoObrigatorioNaoCabe:
            return  # bloquear é resposta válida quando nem o obrigatório cabe
        self.assertLessEqual(turno["context_tokens"], 1200)

    def test_a_provider_that_resumes_is_not_resent_the_history(self):
        from agent.adapters import MockProvider
        from agent.gateway import Gateway, ProviderRegistry
        registro = ProviderRegistry()
        registro.register(MockProvider(reply="ok, retomo sozinho", resumes=True))
        gateway = Gateway(self.core, registro)
        conversa = gateway.start_conversation("exemplo", "Corrigir a sincronização")
        gateway.send_turn(conversa["id"], "mock", "Primeira")
        segundo = gateway.send_turn(conversa["id"], "mock", "Segunda")
        self.assertFalse(segundo["history_resent"])


class RetrySafetyTests(ConversationCase):
    """§3.3: falha após envio com resultado incerto não é repetida sozinha."""

    def test_uncertain_failure_is_not_retried_automatically(self):
        from agent.adapters import MockProvider
        from agent.gateway import Gateway, ProviderRegistry, ProviderTimeout
        registro = ProviderRegistry()
        provedor = MockProvider(fail_with=ProviderTimeout("sem resposta", "mock"),
                                partial="comecei a responder")
        registro.register(provedor)
        gateway = Gateway(self.core, registro)
        conversa = gateway.start_conversation("exemplo", "Corrigir a sincronização")
        with self.assertRaises(ProviderTimeout):
            gateway.send_turn(conversa["id"], "mock", "Qual é o estado?")
        self.assertEqual(provedor.calls, 1, "resultado incerto não pode ser reenviado sozinho")
        execucao = gateway.executions(gateway.conversation(conversa["id"])["turns"][0]["id"])[0]
        self.assertFalse(execucao["safe_to_retry"])


if __name__ == "__main__":
    unittest.main()
