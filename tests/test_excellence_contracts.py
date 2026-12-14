"""Testes dos contratos do Excellence Engine (agent/excellence_contracts.py).

Só validam tipos e regras. Nenhum teste faz chamada de rede, acessa banco ou
importa outros módulos do projeto.
"""
import ast
import dataclasses
import sys
import unittest
from pathlib import Path

import agent.excellence_contracts as contracts
from agent.excellence_contracts import (
    Complexity,
    Constraint,
    EffortLevel,
    EvaluationMethod,
    ExcellenceContractError,
    ExcellenceCriterion,
    ExcellencePlan,
    Intent,
    ValidationKind,
    ValidationStep,
)


def _intent(**overrides):
    base = dict(
        goal="Gerar dashboard de vendas mensais",
        deliverables=("dashboard HTML com KPIs",),
        complexity=Complexity.SIMPLE,
        constraints=(Constraint("usar apenas dados do CSV", explicit=True),),
        questions=(),
    )
    base.update(overrides)
    return Intent(**base)


def _plan(**overrides):
    base = dict(
        strategy="Analisar o CSV, validar os totais e montar o dashboard",
        complexity=Complexity.SIMPLE,
        effort=EffortLevel.ROUTINE,
        suggested_model="modelo rápido com boa qualidade de código",
        required_capabilities=("leitura de CSV", "visualização"),
        suggested_skills=("dashboards profissionais",),
        suggested_tools=("validador de dados",),
        required_agents=(),
        validation_steps=(
            ValidationStep("conferir totais contra o CSV", ValidationKind.AUTOMATED),
        ),
        excellence_criteria=(
            ExcellenceCriterion("totais batem com o CSV", EvaluationMethod.TEST),
        ),
    )
    base.update(overrides)
    return ExcellencePlan(**base)


class IntentTests(unittest.TestCase):
    def test_intencao_valida_passa(self):
        intent = _intent()
        self.assertEqual(intent.goal, "Gerar dashboard de vendas mensais")
        self.assertEqual(intent.complexity, Complexity.SIMPLE)

    def test_intencao_sem_entregavel_e_invalida(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(deliverables=())

    def test_entregavel_so_com_espacos_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(deliverables=("   ",))

    def test_entregaveis_como_texto_solto_sao_recusados(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(deliverables="dashboard")

    def test_objetivo_vazio_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(goal="")

    def test_complexidade_deve_ser_tipo_conhecido(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(complexity="simple")

    def test_restricao_sem_texto_e_invalida(self):
        with self.assertRaises(ExcellenceContractError):
            Constraint("  ", explicit=True)

    def test_restricao_deve_informar_se_e_explicita(self):
        with self.assertRaises(ExcellenceContractError):
            Constraint("sem backend", explicit="sim")

    def test_restricoes_devem_ser_do_tipo_constraint(self):
        with self.assertRaises(ExcellenceContractError):
            _intent(constraints=("sem backend",))

    def test_listas_viram_tuplas_e_intencao_e_imutavel(self):
        intent = _intent(deliverables=["dashboard"], questions=["qual o período?"])
        self.assertIsInstance(intent.deliverables, tuple)
        self.assertIsInstance(intent.questions, tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            intent.goal = "outro objetivo"


class PlanTests(unittest.TestCase):
    def test_plano_valido_passa(self):
        plan = _plan()
        self.assertEqual(plan.effort, EffortLevel.ROUTINE)
        self.assertEqual(len(plan.excellence_criteria), 1)

    def test_plano_sem_criterio_de_excelencia_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            _plan(excellence_criteria=())

    def test_tarefa_critica_sem_etapa_de_validacao_humana_e_invalida(self):
        with self.assertRaises(ExcellenceContractError):
            _plan(complexity=Complexity.CRITICAL, effort=EffortLevel.CRITICAL)

    def test_tarefa_critica_com_so_validacao_automatica_e_invalida(self):
        with self.assertRaises(ExcellenceContractError):
            _plan(
                complexity=Complexity.CRITICAL,
                effort=EffortLevel.CRITICAL,
                validation_steps=(
                    ValidationStep("testes", ValidationKind.AUTOMATED),
                    ValidationStep("revisão independente", ValidationKind.INDEPENDENT_REVIEW),
                ),
            )

    def test_tarefa_critica_com_validacao_humana_passa(self):
        plan = _plan(
            complexity=Complexity.CRITICAL,
            effort=EffortLevel.CRITICAL,
            validation_steps=(
                ValidationStep("testes", ValidationKind.AUTOMATED),
                ValidationStep("aprovação do responsável", ValidationKind.HUMAN),
            ),
        )
        self.assertEqual(plan.complexity, Complexity.CRITICAL)

    def test_tarefa_simples_nao_exige_validacao_humana(self):
        plan = _plan(validation_steps=(ValidationStep("testes", ValidationKind.AUTOMATED),))
        self.assertEqual(plan.complexity, Complexity.SIMPLE)

    def test_plano_sem_estrategia_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            _plan(strategy=" ")

    def test_plano_sem_modelo_sugerido_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            _plan(suggested_model="")

    def test_criterio_exige_metodo_de_verificacao_conhecido(self):
        with self.assertRaises(ExcellenceContractError):
            ExcellenceCriterion("totais batem com o CSV", method="teste")

    def test_criterio_sem_descricao_e_invalido(self):
        with self.assertRaises(ExcellenceContractError):
            ExcellenceCriterion("", EvaluationMethod.RULE)

    def test_etapa_de_validacao_exige_tipo_conhecido(self):
        with self.assertRaises(ExcellenceContractError):
            ValidationStep("testes", kind="automated")

    def test_agentes_podem_ser_vazios(self):
        plan = _plan(required_agents=())
        self.assertEqual(plan.required_agents, ())


class EffortTests(unittest.TestCase):
    def test_niveis_de_esforco_do_plano_mestre(self):
        self.assertEqual(
            {level.value for level in EffortLevel},
            {"routine", "complex", "critical"},
        )

    def test_complexidades_do_plano_mestre(self):
        self.assertEqual(
            {c.value for c in Complexity},
            {"simple", "complex", "critical"},
        )


class IsolationTests(unittest.TestCase):
    def test_modulo_importa_apenas_biblioteca_padrao(self):
        source = Path(contracts.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level > 0:
                self.fail("import relativo: o módulo não pode depender de outros módulos")
        not_stdlib = {r for r in roots if r not in sys.stdlib_module_names}
        self.assertEqual(not_stdlib, set())


if __name__ == "__main__":
    unittest.main()
