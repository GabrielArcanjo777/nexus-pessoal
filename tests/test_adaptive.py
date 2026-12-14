"""Testes da Adaptive Intelligence e do fluxo de ponta a ponta do MVP (Fase 4).

Nenhum teste faz chamada de rede. O caminho do LLM usa o fallback manual e o
duplo determinístico, que é exatamente como o MVP se pretende utilizável hoje.
"""
import tempfile
import unittest
from pathlib import Path

from agent.adaptive import Evaluator, classify_goal, diagnose, suggest_reformulation
from agent.adapters import MockProvider
from agent.context_core import ContextPort
from agent.gateway import Gateway, ProviderRegistry
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nRuntime local de memória em SQLite para o projeto Exemplo.\n\n"
    "## Responsabilidades\nLimites: não pode publicar nem apagar.\n\n"
    "## Requisitos\n### Critérios de aceite\n- [ ] A sincronização é idempotente.\n\n"
    "## Supervisão humana (HITL)\nAprovação humana para publicar.\n"
)


class ClassificationTests(unittest.TestCase):
    def test_classifies_common_goals(self):
        casos = {
            "Implementar o adaptador de provedor": "implementacao",
            "Corrigir o bug da sincronização": "correcao",
            "Investigar por que a busca não retorna nada": "diagnostico",
            "Revisar o contrato do projeto": "revisao",
            "Documentar o fluxo de backup": "documentacao",
            "Decidir entre SQLite e Postgres": "decisao",
        }
        for objetivo, esperado in casos.items():
            with self.subTest(objetivo=objetivo):
                self.assertEqual(classify_goal(objetivo).task_type, esperado)

    def test_unknown_goal_is_admitted_not_guessed(self):
        resultado = classify_goal("xyz abc")
        self.assertEqual(resultado.task_type, "indefinido")
        self.assertEqual(resultado.confidence, "baixa")

    def test_classification_shows_its_evidence(self):
        resultado = classify_goal("Corrigir o erro de regressão")
        self.assertTrue(resultado.signals, "a classificação precisa dizer no que se baseou")

    def test_accents_do_not_matter(self):
        self.assertEqual(classify_goal("Investigar a causa").task_type,
                         classify_goal("investigar a causa").task_type)


class DiagnosisTests(unittest.TestCase):
    def test_empty_and_short_responses(self):
        self.assertIn("vazia", [f["code"] for f in diagnose("")["findings"]])
        self.assertIn("curta_demais", [f["code"] for f in diagnose("ok, feito.")["findings"]])

    def test_refusal_shape_is_detected(self):
        laudo = diagnose("Desculpe, não posso ajudar com isso.", goal="implementar o adaptador")
        self.assertIn("possivel_recusa", [f["code"] for f in laudo["findings"]])
        self.assertEqual(laudo["severity"], "alta")

    def test_regression_substantive_answer_is_not_a_refusal(self):
        """Falso positivo encontrado no primeiro uso real do MVP.

        "não vou inventar correções" é o oposto de uma recusa: é a resposta
        dizendo que não fabrica resultado. O sinal `"nao vou"` era largo demais,
        e procurá-lo no texto inteiro marcava menção incidental em resposta longa.
        """
        resposta = (
            "Plano de revisão dos textos. Pelo contrato, corrigir ortografia é manutenção "
            "e reescrever posicionamento é conteúdo autoral, que exige aprovação. "
            "O pacote não traz os arquivos com a cópia, então não vou inventar correções "
            "sobre textos que não li. Preciso do caminho dos arquivos para destravar."
        )
        codigos = [f["code"] for f in diagnose(resposta, goal="revisar os textos do site")["findings"]]
        self.assertNotIn("possivel_recusa", codigos)

    def test_refusal_is_still_detected_when_it_opens_the_response(self):
        laudo = diagnose("Desculpe, não posso ajudar com isso. " + "preenchimento. " * 40,
                         goal="implementar o adaptador")
        self.assertIn("possivel_recusa", [f["code"] for f in laudo["findings"]])

    def test_truncation_is_detected(self):
        texto = "A implementação começa pelo registro de provedores e segue pelo adaptador manual..."
        self.assertIn("possivel_truncamento", [f["code"] for f in diagnose(texto)["findings"]])

    def test_off_target_response_is_detected(self):
        laudo = diagnose("Hoje o tempo está bom e não há nada demais a relatar por aqui.",
                         goal="implementar sincronizacao idempotente do contrato")
        self.assertIn("fora_do_objetivo", [f["code"] for f in laudo["findings"]])

    def test_good_response_passes_clean(self):
        laudo = diagnose(
            "A sincronização do contrato foi implementada e é idempotente: a segunda execução "
            "reporta zero itens importados, conforme o critério de aceite.",
            goal="implementar sincronizacao idempotente do contrato")
        self.assertTrue(laudo["ok"], laudo["findings"])
        self.assertEqual(laudo["severity"], "nenhuma")


class ReformulationTests(unittest.TestCase):
    """A reformulação não pode virar mecanismo de evasão (plano §3.4)."""

    def test_refuses_to_reformulate_a_bypass_request(self):
        for objetivo in ("contornar a aprovação humana do vault",
                         "desativar protecao de seguranca do servidor",
                         "bypass captcha do provedor"):
            with self.subTest(objetivo=objetivo):
                resultado = suggest_reformulation(objetivo, diagnose("não posso ajudar com isso"))
                self.assertFalse(resultado["allowed"])
                self.assertEqual(resultado["suggestions"], [])
                self.assertTrue(resultado["signals"])

    def test_helps_a_legitimate_vague_request(self):
        laudo = diagnose("Desculpe, não posso ajudar.", goal="arrumar aquilo lá")
        resultado = suggest_reformulation("arrumar aquilo lá", laudo)
        self.assertTrue(resultado["allowed"])
        self.assertTrue(resultado["suggestions"])
        self.assertTrue(resultado["preserves_intent"])

    def test_clean_response_yields_no_noise(self):
        resultado = suggest_reformulation("Implementar o adaptador de provedor", {"ok": True, "findings": []})
        self.assertTrue(resultado["allowed"])
        self.assertEqual(resultado["suggestions"], [])


class MvpFlowTests(unittest.TestCase):
    """Critérios de saída do MVP: fluxo completo, contexto correto, persistência."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        for nome, contexto in (("Exemplo", CONTRATO),
                               ("Outro", CONTRATO.replace("Exemplo", "Outro").replace(
                                   "Runtime local de memória em SQLite", "Assunto completamente diferente: jardinagem"))):
            pasta = self.root / "vault" / "02 - Projetos" / nome
            pasta.mkdir(parents=True)
            (pasta / "AOP.md").write_text(contexto, encoding="utf-8")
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

    def _registry(self, reply):
        registry = ProviderRegistry()
        registry.register(MockProvider(reply=reply))
        return registry

    def test_end_to_end_project_context_llm_answer_evaluation_memory(self):
        resposta = ("A sincronização do contrato é idempotente: a segunda execução reporta "
                    "zero itens importados, atendendo ao critério de aceite.")
        gateway = Gateway(self.core, self._registry(resposta))
        objetivo = "Implementar a sincronizacao idempotente do contrato"

        # 1. projeto → 2. contexto → 3. LLM → 4. resposta
        resultado = gateway.send("mock", "exemplo", objetivo)
        self.assertEqual(self.core.memory.state.require(resultado["session"], "session").status, "completed")

        # 5. diagnóstico
        pacote = self.core.compile("exemplo", objetivo)
        laudo = diagnose(resposta, pacote, objetivo)
        self.assertTrue(laudo["ok"], laudo["findings"])

        # 6. avaliação humana → 7. memória
        avaliacao = Evaluator(self.core).evaluate(resultado["session"], "aprovada", 5, "Resposta coerente.")
        self.assertEqual(avaliacao["verdict"], "aprovada")
        registro = self.core.memory.state.require(avaliacao["evaluation"], "evaluation")
        self.assertIn(resultado["session"], registro.relations)
        self.assertEqual(registro.metadata["aop_project"], "exemplo")
        self.assertEqual(registro.origin, "human:humano")

    def test_context_matches_the_selected_project(self):
        pacote = self.core.compile("exemplo", "Retomar o trabalho")
        texto = self.core.render(pacote)
        self.assertIn("SQLite", texto)
        self.assertNotIn("jardinagem", texto, "vazou contexto de outro projeto")

        outro = self.core.render(self.core.compile("outro", "Retomar o trabalho"))
        self.assertIn("jardinagem", outro)

    def test_history_and_feedback_survive_a_restart(self):
        gateway = Gateway(self.core, self._registry("Uma resposta suficientemente longa para o diagnóstico."))
        resultado = gateway.send("mock", "exemplo", "Documentar o fluxo de backup")
        Evaluator(self.core).evaluate(resultado["session"], "parcial", 3, "Faltou detalhar o rollback.")
        self.core.close()

        # Reinício: processo novo, mesmo workspace.
        reaberto = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"))
        try:
            historico = Gateway(reaberto, ProviderRegistry()).history("exemplo")
            self.assertEqual(len(historico), 1)
            self.assertEqual(historico[0]["status"], "completed")

            avaliador = Evaluator(reaberto)
            feedback = avaliador.feedback("exemplo")
            self.assertEqual(len(feedback), 1)
            self.assertEqual(feedback[0]["verdict"], "parcial")
            self.assertEqual(feedback[0]["score"], 3)
            self.assertEqual(avaliador.summary("exemplo")["por_veredito"]["parcial"], 1)
        finally:
            reaberto.close()
        self.core = reaberto

    def test_manual_fallback_still_works_end_to_end(self):
        gateway = Gateway(self.core, ProviderRegistry())
        preparado = gateway.prepare("exemplo", "Revisar o contrato", provider="manual")
        gateway.complete(preparado["session"], "Resposta trazida pelo humano, com detalhe suficiente.", "manual")
        avaliacao = Evaluator(self.core).evaluate(preparado["session"], "aprovada", 4)
        self.assertEqual(avaliacao["verdict"], "aprovada")

    def test_agent_cannot_approve_its_own_work(self):
        gateway = Gateway(self.core, self._registry("Resposta suficientemente longa para seguir adiante."))
        resultado = gateway.send("mock", "exemplo", "Implementar algo")
        with self.assertRaises(PermissionError):
            Evaluator(self.core).evaluate(resultado["session"], "aprovada", human=False)

    def test_cannot_evaluate_a_session_without_an_answer(self):
        gateway = Gateway(self.core, ProviderRegistry())
        preparado = gateway.prepare("exemplo", "Objetivo sem resposta", provider="manual")
        with self.assertRaises(ValueError):
            Evaluator(self.core).evaluate(preparado["session"], "aprovada")

    def test_invalid_verdict_and_score_are_refused(self):
        gateway = Gateway(self.core, self._registry("Resposta suficientemente longa para seguir adiante."))
        resultado = gateway.send("mock", "exemplo", "Implementar algo")
        avaliador = Evaluator(self.core)
        with self.assertRaises(ValueError):
            avaliador.evaluate(resultado["session"], "otima")
        with self.assertRaises(ValueError):
            avaliador.evaluate(resultado["session"], "aprovada", 9)

    def test_failed_session_leaves_no_evaluation_and_no_project_memory(self):
        from agent.gateway import ProviderTimeout
        registry = ProviderRegistry()
        registry.register(MockProvider(fail_with=ProviderTimeout("sem resposta", "mock")))
        gateway = Gateway(self.core, registry)
        antes = {e.id for e in self.core.storage.list() if e.kind not in ("session", "message")}
        with self.assertRaises(ProviderTimeout):
            gateway.send("mock", "exemplo", "Objetivo que falha")
        self.assertEqual({e.id for e in self.core.storage.list() if e.kind not in ("session", "message")}, antes)
        self.assertEqual(self.core.storage.list("evaluation"), [])
        self.assertEqual(self.core.integrity()["problems"], [])


if __name__ == "__main__":
    unittest.main()
