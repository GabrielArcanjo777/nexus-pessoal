"""Contratos da conversa persistente no Provider Gateway (5A.2).

Tudo usa workspace e vault temporários. Nenhum provedor externo é chamado.
"""
import tempfile
import unittest
from pathlib import Path

from agent.adapters import MockProvider
from agent.browser_adapter import BrowserProvider
from agent.context_core import ContextPort
from agent.compiler import ContextoObrigatorioNaoCabe
from agent.gateway import (
    ConnectionState,
    Gateway,
    ProviderRegistry,
    ProviderTimeout,
    ProviderUnavailable,
)
from agent.storage import Storage


CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto temporário para testar conversa.\n\n"
    "## Responsabilidades\nAtuar como executor.\n"
    "### Limites\n- Não publicar sem aprovação.\n\n"
    "## Requisitos\n- Preservar o histórico da conversa.\n"
    "### Critérios de aceite\n- [ ] O histórico deve ser íntegro.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
)


class CapturingMockProvider(MockProvider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prompts = []

    def send(self, prompt, context):
        self.prompts.append(prompt)
        return super().send(prompt, context)


class ConversationGatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        project = self.root / "vault" / "02 - Projetos" / "Exemplo"
        project.mkdir(parents=True)
        (project / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.core = ContextPort(
            Storage(data / "agent.db", data / "events.jsonl"),
            vault=self.root / "vault",
        )
        self.core.sync()

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    @staticmethod
    def registry(provider):
        registry = ProviderRegistry()
        registry.register(provider)
        return registry

    def test_two_turns_persist_and_resend_only_needed_history(self):
        provider = CapturingMockProvider(reply="resposta anterior")
        gateway = Gateway(self.core, self.registry(provider))
        conversation = gateway.start_conversation("exemplo", "Corrigir exportação")

        first = gateway.send_turn(conversation["id"], "mock", "primeira pergunta")
        second = gateway.send_turn(conversation["id"], "mock", "segunda pergunta")

        self.assertEqual(first["status"], "answered")
        self.assertEqual(second["status"], "answered")
        self.assertTrue(second["history_resent"])
        self.assertIn("Pergunta: primeira pergunta", provider.prompts[1])
        self.assertIn("Resposta: resposta anterior", provider.prompts[1])

        saved = gateway.conversation(conversation["id"])
        self.assertEqual(len(saved["turns"]), 2)
        self.assertEqual([t["index"] for t in saved["turns"]], [1, 2])
        executions = gateway.executions(second["id"])
        self.assertEqual(len(executions), 1)
        self.assertEqual(executions[0]["model"], "mock-1")
        self.assertEqual(self.core.integrity()["problems"], [])

    def test_prepared_context_is_the_exact_payload_sent_and_is_single_use(self):
        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        message = "Corrigir a exportação com segurança"
        package = self.core.compile("exemplo", message, max_tokens=3000)
        plan = {"planner": {"status": "planner"}, "project": "exemplo"}
        prepared = gateway.prepare_turn_from_package(
            "mock", message, package, plan, max_tokens=3000
        )

        self.assertEqual(prepared["digest"], self.core.memory.state.require(
            prepared["id"], "prepared_context").metadata["prompt_digest"])
        turn = gateway.send_turn(
            prepared["conversation"], "mock", message,
            max_tokens=3000, prepared_id=prepared["id"],
        )
        self.assertEqual(provider.prompts, [prepared["prompt"]])
        self.assertEqual(turn["prompt_sent"], prepared["prompt"])
        self.assertEqual(turn["prepared_id"], prepared["id"])
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "consumed")

        with self.assertRaises(ValueError):
            gateway.send_turn(
                prepared["conversation"], "mock", message,
                max_tokens=3000, prepared_id=prepared["id"],
            )
        self.assertEqual(provider.calls, 1)

    def test_prepared_context_rejects_changed_message_without_consuming(self):
        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        message = "Primeira mensagem"
        package = self.core.compile("exemplo", message, max_tokens=3000)
        prepared = gateway.prepare_turn_from_package(
            "mock", message, package, {"plan": "A"}, max_tokens=3000
        )

        with self.assertRaisesRegex(ValueError, "não corresponde"):
            gateway.send_turn(
                prepared["conversation"], "mock", "mensagem alterada",
                max_tokens=3000, prepared_id=prepared["id"],
            )
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "prepared")
        self.assertEqual(provider.calls, 0)

    def test_prepared_context_rejects_body_tampering(self):
        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        message = "Preservar o conteúdo revisado"
        package = self.core.compile("exemplo", message, max_tokens=3000)
        prepared = gateway.prepare_turn_from_package(
            "mock", message, package, {"plan": "B"}, max_tokens=3000
        )
        entity = self.core.memory.state.require(prepared["id"])
        self.core.memory.state.update(entity.id, body=entity.body + "\nconteúdo alterado")

        with self.assertRaisesRegex(ValueError, "integridade"):
            gateway.send_turn(
                prepared["conversation"], "mock", message,
                max_tokens=3000, prepared_id=prepared["id"],
            )
        self.assertEqual(provider.calls, 0)

    def test_prepared_context_expires_and_cannot_be_sent(self):
        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        message = "Enviar somente após revisão válida"
        package = self.core.compile("exemplo", message, max_tokens=3000)
        prepared = gateway.prepare_turn_from_package(
            "mock", message, package, {"plan": "expiry"}, max_tokens=3000
        )
        entity = self.core.memory.state.require(prepared["id"])
        self.core.memory.state.update(
            entity.id,
            metadata={**entity.metadata, "expires_at": "2000-01-01T00:00:00+00:00"},
        )

        with self.assertRaisesRegex(ValueError, "expirou"):
            gateway.send_turn(
                prepared["conversation"], "mock", message,
                max_tokens=3000, prepared_id=prepared["id"],
            )
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "expired")
        self.assertEqual(provider.calls, 0)

    def test_prepared_context_claim_is_atomic_across_storage_connections(self):
        import threading

        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        message = "Evitar envio duplicado"
        package = self.core.compile("exemplo", message, max_tokens=3000)
        prepared = gateway.prepare_turn_from_package(
            "mock", message, package, {"plan": "claim"}, max_tokens=3000
        )
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def claim():
            storage = Storage(self.core.storage.db_path, self.core.storage.event_path)
            try:
                barrier.wait()
                results.append(storage.claim(prepared["id"], "prepared_context", "prepared", "claimed"))
            except Exception as error:
                errors.append(error)
            finally:
                storage.close()

        threads = [threading.Thread(target=claim), threading.Thread(target=claim)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(sum(result is not None for result in results), 1)
        versions = self.core.storage.versions(prepared["id"])
        self.assertEqual(versions[-1]["event_type"], "prepared_context_claimed")
        self.assertEqual(versions[-1]["snapshot"]["status"], "claimed")

    def test_provider_that_resumes_conversation_does_not_receive_duplicate_history(self):
        provider = CapturingMockProvider(reply="resposta", resumes=True)
        gateway = Gateway(self.core, self.registry(provider))
        conversation = gateway.start_conversation("exemplo", "Tarefa")
        gateway.send_turn(conversation["id"], "mock", "primeira pergunta")
        second = gateway.send_turn(conversation["id"], "mock", "segunda pergunta")

        self.assertFalse(second["history_resent"])
        self.assertNotIn("Pergunta: primeira pergunta", provider.prompts[1])

    def test_partial_failure_is_preserved_and_never_retried_automatically(self):
        provider = MockProvider(
            fail_with=ProviderTimeout("resposta interrompida", "mock"),
            partial="trecho parcial já recebido",
        )
        gateway = Gateway(self.core, self.registry(provider))
        conversation = gateway.start_conversation("exemplo", "Tarefa")

        with self.assertRaises(ProviderTimeout):
            gateway.send_turn(conversation["id"], "mock", "pergunta")

        turn = gateway.conversation(conversation["id"])["turns"][0]
        execution = gateway.executions(turn["id"])[0]
        self.assertEqual(turn["status"], "failed")
        self.assertEqual(execution["status"], "incomplete")
        self.assertEqual(execution["partial"], "trecho parcial já recebido")
        self.assertFalse(execution["safe_to_retry"])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.core.integrity()["problems"], [])

    def test_mandatory_context_failure_creates_no_turn_or_execution(self):
        provider = CapturingMockProvider(reply="não deveria ser chamado")
        gateway = Gateway(self.core, self.registry(provider))
        conversation = gateway.start_conversation("exemplo", "Tarefa")

        with self.assertRaises(ContextoObrigatorioNaoCabe):
            gateway.send_turn(
                conversation["id"], "mock", "pergunta", max_tokens=100
            )

        saved = gateway.conversation(conversation["id"])
        self.assertEqual(saved["turns"], [])
        current = self.core.memory.state.require(conversation["id"], "conversation")
        self.assertEqual(current.metadata["turns"], 0)
        self.assertEqual(provider.calls, 0)
        self.assertEqual(self.core.storage.list("turn"), [])
        self.assertEqual(self.core.storage.list("execution"), [])

    def test_blocked_browser_provider_is_not_misreported_as_unavailable(self):
        availability = BrowserProvider().availability()
        self.assertEqual(availability.resolved_state(), ConnectionState.BLOCKED)

        gateway = Gateway(self.core, self.registry(BrowserProvider()))
        conversation = gateway.start_conversation("exemplo", "Tarefa")
        with self.assertRaises(ProviderUnavailable):
            gateway.send_turn(conversation["id"], "browser", "pergunta")

        self.assertEqual(gateway.conversation(conversation["id"])["turns"], [])
        self.assertEqual(self.core.storage.list("execution"), [])


if __name__ == "__main__":
    unittest.main()
