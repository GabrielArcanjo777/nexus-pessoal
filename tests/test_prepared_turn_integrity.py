"""Integridade do turno preparado: concorrência, histórico congelado e fallback manual.

Auditoria do fluxo Planner → prepare → revisão → Gateway (29/11/2026). Gaps
reproduzidos aqui antes da correção:

- G1: o pacote congela o histórico da conversa; se a conversa avança entre a
  preparação e o envio, o pacote ainda era aceito e o modelo recebia um
  histórico sem o último turno.
- G2: dois pacotes diferentes da mesma conversa, enviados ao mesmo tempo,
  geravam dois turnos com o mesmo índice.
- G3: um pacote do provedor manual podia ir a `send_turn`, que consumia o
  pacote, criava turno e só então falhava no adaptador manual.
- G4: o fallback manual não tinha caminho para registrar a resposta colada
  contra o pacote revisado.
- G5: restaurar um backup feito entre a preparação e o envio revivia um pacote
  já enviado, permitindo replay.

Tudo em workspace e vault temporários. Nenhum provedor externo é chamado.
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.adapters import ManualProvider, MockProvider
from agent.context_core import ContextPort
from agent.gateway import Gateway, ProviderRegistry, ProviderTimeout, ProviderUnavailable
from agent.memory import ApprovalRequired
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto temporário para testar o turno preparado.\n\n"
    "## Responsabilidades\nAtuar como executor.\n"
    "### Limites\n- Não publicar sem aprovação.\n\n"
    "## Requisitos\n- Preservar o histórico da conversa.\n"
    "### Critérios de aceite\n- [ ] O payload enviado é o revisado.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
)


class LentoProvider(MockProvider):
    """Segura o envio para que dois envios concorrentes se sobreponham."""

    def __init__(self, espera: float = 0.4):
        super().__init__(reply="resposta lenta")
        self.espera = espera
        self.prompts: list[str] = []
        self._lock = threading.Lock()

    def send(self, prompt, context):
        with self._lock:
            self.prompts.append(prompt)
        time.sleep(self.espera)
        return super().send(prompt, context)


class CapturingMockProvider(MockProvider):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.prompts: list[str] = []

    def send(self, prompt, context):
        self.prompts.append(prompt)
        return super().send(prompt, context)


class PreparedTurnCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        self.data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"),
                                vault=self.root / "vault")
        self.core.sync()

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    @staticmethod
    def registry(*providers):
        registry = ProviderRegistry()
        for provider in providers:
            registry.register(provider)
        return registry

    def preparar(self, gateway, mensagem, provider="mock", conversation_id=None):
        pacote = self.core.compile("exemplo", mensagem, max_tokens=3000)
        return gateway.prepare_turn_from_package(provider, mensagem, pacote, {"plan": mensagem},
                                                 conversation_id=conversation_id, max_tokens=3000)


class HistoricoCongeladoTests(PreparedTurnCase):
    def test_pacote_preparado_antes_de_outro_turno_e_recusado(self):
        provider = CapturingMockProvider(reply="primeira resposta")
        gateway = Gateway(self.core, self.registry(provider))
        primeiro = self.preparar(gateway, "Primeira pergunta")
        conversa = primeiro["conversation"]
        segundo = self.preparar(gateway, "Segunda pergunta", conversation_id=conversa)

        gateway.send_turn(conversa, "mock", "Primeira pergunta", max_tokens=3000, prepared_id=primeiro["id"])
        with self.assertRaisesRegex(ValueError, "conversa avançou"):
            gateway.send_turn(conversa, "mock", "Segunda pergunta", max_tokens=3000, prepared_id=segundo["id"])

        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(gateway.conversation(conversa)["turns"]), 1)
        self.assertEqual(self.core.memory.state.require(segundo["id"]).status, "superseded")

    def test_pacote_preparado_depois_do_turno_carrega_o_historico_e_e_aceito(self):
        provider = CapturingMockProvider(reply="primeira resposta")
        gateway = Gateway(self.core, self.registry(provider))
        primeiro = self.preparar(gateway, "Primeira pergunta")
        conversa = primeiro["conversation"]
        gateway.send_turn(conversa, "mock", "Primeira pergunta", max_tokens=3000, prepared_id=primeiro["id"])

        segundo = self.preparar(gateway, "Segunda pergunta", conversation_id=conversa)
        self.assertIn("Resposta: primeira resposta", segundo["prompt"])
        turno = gateway.send_turn(conversa, "mock", "Segunda pergunta", max_tokens=3000, prepared_id=segundo["id"])
        self.assertEqual(turno["index"], 2)
        self.assertEqual(provider.prompts[-1], segundo["prompt"])


class ConcorrenciaTests(PreparedTurnCase):
    def test_envios_concorrentes_na_mesma_conversa_nao_duplicam_turno(self):
        provider = LentoProvider()
        gateway = Gateway(self.core, self.registry(provider))
        a = self.preparar(gateway, "Pergunta A")
        conversa = a["conversation"]
        b = self.preparar(gateway, "Pergunta B", conversation_id=conversa)
        barreira = threading.Barrier(2)
        sucessos, erros = [], []

        def enviar(prepared, mensagem):
            core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.root / "vault")
            try:
                barreira.wait()
                Gateway(core, self.registry(provider)).send_turn(
                    conversa, "mock", mensagem, max_tokens=3000, prepared_id=prepared["id"])
                sucessos.append(mensagem)
            except ValueError as erro:
                erros.append(str(erro))
            finally:
                core.close()

        threads = [threading.Thread(target=enviar, args=(a, "Pergunta A")),
                   threading.Thread(target=enviar, args=(b, "Pergunta B"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(len(sucessos), 1, (sucessos, erros))
        self.assertEqual(len(erros), 1, erros)
        self.assertEqual(len(provider.prompts), 1)
        turnos = gateway.conversation(conversa)["turns"]
        self.assertEqual([t["index"] for t in turnos], [1])
        self.assertEqual(gateway.conversation(conversa)["status"], "open")

    def test_conversa_volta_a_ficar_aberta_depois_de_falha_do_provedor(self):
        provider = MockProvider(fail_with=ProviderTimeout("tempo esgotado", "mock"))
        gateway = Gateway(self.core, self.registry(provider))
        prepared = self.preparar(gateway, "Pergunta que falha")
        with self.assertRaises(ProviderTimeout):
            gateway.send_turn(prepared["conversation"], "mock", "Pergunta que falha",
                              max_tokens=3000, prepared_id=prepared["id"])
        self.assertEqual(gateway.conversation(prepared["conversation"])["status"], "open")
        # O pacote não volta: resultado incerto não autoriza repetir o mesmo envio.
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "consumed")


class FallbackManualTests(PreparedTurnCase):
    def setUp(self):
        super().setUp()
        self.mock = CapturingMockProvider(reply="resposta automática")
        self.gateway = Gateway(self.core, self.registry(ManualProvider(), self.mock))

    def test_pacote_manual_e_preparado_e_a_resposta_colada_e_registrada(self):
        prepared = self.preparar(self.gateway, "Revisar a exportação", provider="manual")
        self.assertEqual(prepared["provider"], "manual")
        turno = self.gateway.record_manual_turn(
            prepared["conversation"], "Revisar a exportação", "Resposta colada pelo usuário.",
            prepared_id=prepared["id"], max_tokens=3000, model="modelo-informado-pelo-usuario")

        self.assertEqual(turno["status"], "answered")
        self.assertEqual(turno["prompt_sent"], prepared["prompt"])
        self.assertEqual(turno["prepared_id"], prepared["id"])
        execucao = self.gateway.executions(turno["id"])[-1]
        self.assertEqual(execucao["provider"], "manual")
        self.assertEqual(execucao["model"], "modelo-informado-pelo-usuario")
        self.assertEqual(execucao["response"], "Resposta colada pelo usuário.")
        self.assertEqual(execucao["cost"], "desconhecido")
        entidade = self.core.memory.state.require(execucao["id"], "execution")
        self.assertEqual(entidade.metadata["confianca"], "nao_confiavel")
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "consumed")
        self.assertEqual(self.mock.calls, 0)

        with self.assertRaises(ValueError):
            self.gateway.record_manual_turn(
                prepared["conversation"], "Revisar a exportação", "De novo",
                prepared_id=prepared["id"], max_tokens=3000)

    def test_modelo_nao_informado_fica_desconhecido(self):
        prepared = self.preparar(self.gateway, "Revisar", provider="manual")
        turno = self.gateway.record_manual_turn(prepared["conversation"], "Revisar", "ok",
                                                prepared_id=prepared["id"], max_tokens=3000)
        self.assertEqual(self.gateway.executions(turno["id"])[-1]["model"], "desconhecido")

    def test_resposta_vazia_e_recusada_sem_consumir_o_pacote(self):
        prepared = self.preparar(self.gateway, "Revisar", provider="manual")
        with self.assertRaises(ValueError):
            self.gateway.record_manual_turn(prepared["conversation"], "Revisar", "   ",
                                            prepared_id=prepared["id"], max_tokens=3000)
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "prepared")
        self.assertEqual(self.gateway.conversation(prepared["conversation"])["turns"], [])

    def test_pacote_manual_nao_vai_para_envio_automatico(self):
        prepared = self.preparar(self.gateway, "Revisar", provider="manual")
        with self.assertRaises(ProviderUnavailable):
            self.gateway.send_turn(prepared["conversation"], "manual", "Revisar",
                                   max_tokens=3000, prepared_id=prepared["id"])
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "prepared")
        self.assertEqual(self.gateway.conversation(prepared["conversation"])["turns"], [])

    def test_pacote_automatico_nao_pode_ser_registrado_como_manual(self):
        prepared = self.preparar(self.gateway, "Revisar", provider="mock")
        with self.assertRaises(ValueError):
            self.gateway.record_manual_turn(prepared["conversation"], "Revisar", "colado",
                                            prepared_id=prepared["id"], max_tokens=3000)
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "prepared")


class RestauracaoNaoReviveTests(PreparedTurnCase):
    def test_backup_anterior_ao_envio_nao_permite_replay_depois_do_restore(self):
        provider = CapturingMockProvider(reply="resposta")
        gateway = Gateway(self.core, self.registry(provider))
        prepared = self.preparar(gateway, "Enviar uma vez")
        backup = self.core.backup(self.root / "backups", include_vault=False, label="entre-prepare-e-envio")
        gateway.send_turn(prepared["conversation"], "mock", "Enviar uma vez",
                          max_tokens=3000, prepared_id=prepared["id"])

        memory = self.core.memory
        with self.assertRaises(ApprovalRequired) as pedido:
            memory.restore(backup["path"], self.root, human=True)
        memory.decide_approval(pedido.exception.approval.id, True, "humano-teste", human=True)
        resultado = memory.restore(backup["path"], self.root, human=True)
        self.assertIn(prepared["id"], resultado["prepared_contexts_expired"])

        self.core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.root / "vault")
        reaberto = Gateway(self.core, self.registry(provider))
        self.assertEqual(self.core.memory.state.require(prepared["id"]).status, "expired")
        with self.assertRaises(ValueError):
            reaberto.send_turn(prepared["conversation"], "mock", "Enviar uma vez",
                               max_tokens=3000, prepared_id=prepared["id"])
        self.assertEqual(provider.calls, 1)


if __name__ == "__main__":
    unittest.main()
