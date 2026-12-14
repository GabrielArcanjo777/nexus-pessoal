"""Testes do Intent Intelligence (Excellence Engine §3.1).

Nenhum teste faz rede, executa código ou depende de modelo: a análise é por
regra e cada decisão carrega a evidência que a sustentou.
"""
import json
import unittest

from agent.intent_intelligence import analyze_intent


class VagueRequestTests(unittest.TestCase):
    def test_vague_request_asks_instead_of_inventing_deliverable(self):
        r = analyze_intent("melhora isso aí")
        self.assertEqual(r.deliverables, [], "nenhum entregável pode ser inventado")
        self.assertTrue(r.needs_user_input)
        ids = {q.id for q in r.questions}
        self.assertIn("entregavel", ids)
        self.assertIn("referente", ids)
        self.assertIn("criterio", ids)

    def test_alternative_reading_becomes_question(self):
        r = analyze_intent("Gerar o relatório de vendas em PDF ou planilha para a diretoria.")
        escolha = [q for q in r.questions if q.id.startswith("escolha")]
        self.assertEqual(len(escolha), 1)
        self.assertEqual(escolha[0].readings, ["pdf", "planilha"])

    def test_or_inside_prohibition_is_not_a_choice(self):
        r = analyze_intent("Escrever testes para agent/x.py sem rede ou instalação.")
        self.assertFalse(any(q.id.startswith("escolha") for q in r.questions))


class RestrictionTests(unittest.TestCase):
    def test_inferred_restriction_is_marked_and_kept_apart(self):
        r = analyze_intent("Migrar o banco de dados de clientes para o novo schema, sem parar o serviço.")
        self.assertTrue(r.implicit_restrictions)
        for c in r.implicit_restrictions:
            self.assertEqual(c.origin, "inferida")
            self.assertTrue(c.rule, "inferência sem regra não é auditável")
            self.assertTrue(c.trigger)
        for c in r.explicit_restrictions:
            self.assertEqual(c.origin, "explicita")
        explicitos = [c.text for c in r.explicit_restrictions]
        self.assertIn("sem parar o serviço", explicitos)
        # o inferido nunca aparece como se tivesse sido dito
        textos_inferidos = {c.text for c in r.implicit_restrictions}
        self.assertTrue(textos_inferidos.isdisjoint(explicitos))
        d = r.to_dict()
        self.assertTrue(all(c["origin"] == "explicita" for c in d["restrictions"]["explicit"]))
        self.assertTrue(all(c["origin"] == "inferida" for c in d["restrictions"]["implicit"]))

    def test_explicit_restriction_is_verbatim_from_text(self):
        texto = "Criar o módulo agent/foo.py, apenas arquivos novos, nunca alterar o banco."
        r = analyze_intent(texto)
        for c in r.explicit_restrictions:
            self.assertIn(c.text, texto)


class FullyDefinedTests(unittest.TestCase):
    def test_fully_defined_request_has_no_questions(self):
        r = analyze_intent(
            "Escrever testes unitários em Python para a função parse_date em agent/dates.py, "
            "sem dependências novas.")
        self.assertEqual(r.questions, [])
        self.assertFalse(r.needs_user_input)
        nomes = [d.name for d in r.deliverables]
        self.assertIn("testes", nomes)
        # o arquivo é alvo dos testes ("em agent/dates.py"), não produto entregue
        self.assertNotIn("arquivo agent/dates.py", nomes)
        self.assertIn("arquivo agent/dates.py", r.targets)
        self.assertIn("em Python", [c.text for c in r.explicit_restrictions])
        self.assertEqual(r.status, "definida")
        self.assertEqual(r.complexity, "simples")

    def test_context_answers_suppress_questions(self):
        sem = analyze_intent("melhora isso aí")
        com = analyze_intent("melhora isso aí", context={
            "referente": "a função de busca em agent/retrieval.py",
            "entregaveis": ["patch da função de busca"],
            "criterio": "latência abaixo de 200 ms",
        })
        self.assertTrue(sem.questions)
        self.assertEqual(com.questions, [])
        self.assertEqual({a["question_id"] for a in com.answered_by_context},
                         {"referente", "entregavel", "criterio"})
        # entregável vindo do contexto fica marcado como contexto, não como texto
        self.assertEqual([d.origin for d in com.deliverables], ["contexto"])


class UndefinedTests(unittest.TestCase):
    def test_nonsense_returns_undefined_with_low_confidence(self):
        r = analyze_intent("xkqz blorf wmpt zzzv")
        self.assertEqual(r.status, "indefinida")
        self.assertEqual(r.objective.status, "indefinido")
        self.assertEqual(r.confidence, "baixa")
        self.assertEqual(r.deliverables, [])
        self.assertTrue(r.needs_user_input)

    def test_empty_text_is_undefined(self):
        r = analyze_intent("   ")
        self.assertEqual(r.status, "indefinida")
        self.assertEqual(r.confidence, "baixa")


class ComplexityTests(unittest.TestCase):
    def test_critical_requires_human_validation(self):
        r = analyze_intent("Apagar os registros antigos de clientes do banco de produção.")
        self.assertEqual(r.complexity, "critica")
        self.assertTrue(r.requires_human_validation)
        self.assertTrue(r.human_validation_reasons)
        self.assertTrue(r.to_dict()["requires_human_validation"])
        # "clientes" como dono dos dados não é destinatário externo
        self.assertNotIn("revisar_antes_de_enviar", [c.kind for c in r.implicit_restrictions])

    def test_simple_does_not_require_human_validation(self):
        r = analyze_intent("Escrever testes unitários para a função parse_date em agent/dates.py.")
        self.assertEqual(r.complexity, "simples")
        self.assertFalse(r.requires_human_validation)

    def test_complex_request(self):
        r = analyze_intent("Refatorar a arquitetura do pipeline e integrar o gateway com o roteador, "
                           "com testes, documentação e um plano de migração.")
        self.assertEqual(r.complexity, "complexa")


class AuditabilityTests(unittest.TestCase):
    def test_result_is_serializable_and_reuses_task_classification(self):
        r = analyze_intent("Corrigir o bug da sincronização em agent/aop.py.")
        d = json.loads(json.dumps(r.to_dict(), ensure_ascii=False))
        self.assertEqual(d["task"]["task_type"], "correcao")
        self.assertEqual(d["method"], "regras")
        self.assertEqual(r.objective.action, "corrigir")
        for item in r.deliverables:
            self.assertTrue(item.evidence)

    def test_deterministic(self):
        t = "Gerar o relatório de vendas em PDF ou planilha."
        self.assertEqual(analyze_intent(t).to_dict(), analyze_intent(t).to_dict())


if __name__ == "__main__":
    unittest.main()
