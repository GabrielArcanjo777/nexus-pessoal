"""Os módulos trocam valores com o mesmo vocabulário.

Revisão de integração: a intenção devolvia "critica" e os contratos só aceitavam
"critical"; a avaliação de resultados e o aprendizado nomeavam os métodos de
formas diferentes, e o aprendizado não tinha categoria para "relatório externo".
"""
import unittest

from agent import outcome_benchmark as ob
from agent.adaptive_learning import Evaluation
from agent.excellence_contracts import Complexity
from agent.intent_intelligence import analyze_intent


class ComplexidadeTests(unittest.TestCase):
    def test_contratos_aceitam_a_complexidade_da_intencao(self):
        intencao = analyze_intent("Corrigir uma falha critica de seguranca no login de producao")
        valor = getattr(intencao.complexity, "value", intencao.complexity)
        self.assertEqual(Complexity(valor), Complexity.CRITICAL)

    def test_sinonimos_em_portugues(self):
        self.assertIs(Complexity("simples"), Complexity.SIMPLE)
        self.assertIs(Complexity("complexa"), Complexity.COMPLEX)
        self.assertIs(Complexity("crítica"), Complexity.CRITICAL)

    def test_intermediaria_do_router_vira_o_tratamento_mais_cuidadoso(self):
        self.assertIs(Complexity("intermediaria"), Complexity.COMPLEX)

    def test_valor_desconhecido_continua_recusado(self):
        with self.assertRaises(ValueError):
            Complexity("qualquer-coisa")


class MetodoDeAvaliacaoTests(unittest.TestCase):
    def test_todo_metodo_da_avaliacao_e_aceito_pelo_aprendizado(self):
        for metodo in ob.METODOS:
            Evaluation(method=metodo, score=None, passed=True, evaluator="nexus")

    def test_relatorio_externo_nunca_conta_como_medida(self):
        avaliacao = Evaluation(method=ob.METODO_RELATORIO_EXTERNO, score=None, passed=True, evaluator="nexus")
        self.assertFalse(avaliacao.is_measurement)

    def test_teste_automatizado_vira_metodo_canonico(self):
        avaliacao = Evaluation(method=ob.METODO_TESTE, score=None, passed=True, evaluator="pytest")
        self.assertEqual(avaliacao.method, "automated_test")
        self.assertTrue(avaliacao.is_measurement)


if __name__ == "__main__":
    unittest.main()
