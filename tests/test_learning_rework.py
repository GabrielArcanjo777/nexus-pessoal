"""Correções e erros descobertos depois contam no desempenho.

Revisão de integração: um modelo que precisou de correção em 10 de 10 execuções e
teve 10 erros descobertos depois era declarado melhor que outro sem correção.
"""
import unittest

from agent.adaptive_learning import AdaptiveLearning, Evaluation, ExecutionRecord, InMemoryHistory


def _registro(i, modelo, passou, correcoes=(), tardios=()):
    return ExecutionRecord(
        execution_id=f"{modelo}-{i}", timestamp="2026-11-29T10:00:00+00:00", project_id="p",
        model_id=modelo, task_category="arquitetura", task_domain="software", complexity="complexa",
        strategy="qualidade_maxima", corrections_needed=correcoes, late_errors=tardios,
        evaluation=Evaluation(method="automated_test", score=None, passed=passou, evaluator="pytest"))


class RetrabalhoContaTests(unittest.TestCase):
    def setUp(self):
        self.L = AdaptiveLearning(InMemoryHistory())

    def test_modelo_com_retrabalho_nao_vence_modelo_limpo(self):
        for i in range(10):
            self.L.record(_registro(i, "modelo-A", True, ("refazer modulo",), ("bug em producao",)))
            self.L.record(_registro(i, "modelo-B", i != 0))
        self.assertEqual(self.L.compare("arquitetura", "modelo-A", "modelo-B").better, "modelo-B")

    def test_erro_descoberto_depois_derruba_a_taxa(self):
        for i in range(10):
            self.L.record(_registro(i, "modelo-A", True))
        antes = self.L.summarize()[("arquitetura", "modelo-A")].performance.success_rate
        self.L.report_late_error("modelo-A-0", "falha encontrada em producao")
        depois = self.L.summarize()[("arquitetura", "modelo-A")].performance.success_rate
        self.assertEqual(antes, 1.0)
        self.assertLess(depois, antes)

    def test_taxas_de_retrabalho_ficam_visiveis(self):
        for i in range(10):
            self.L.record(_registro(i, "modelo-A", True, ("ajuste",) if i < 3 else ()))
        bloco = self.L.summarize()[("arquitetura", "modelo-A")].performance
        self.assertAlmostEqual(bloco.correction_rate, 0.3)
        self.assertEqual(bloco.late_error_rate, 0.0)


if __name__ == "__main__":
    unittest.main()
