"""Testes do Excellence Planner (§3.4, §16 item 1).

Todas as dependências (domínio, skills, modelos, agentes, avaliação, custo) são
dublês locais: o planner não importa as branches ainda não integradas.
"""
from __future__ import annotations

import unittest

from agent.excellence_planner import (
    AgentAssignment,
    AgentOffer,
    Complexity,
    DomainProfile,
    ExcellencePlanner,
    Gain,
    Justification,
    ModelOffer,
    PlannedStep,
    PlannerIntent,
    PlanRejected,
    PlannerPlan,
    QualityCriterion,
    SkillOffer,
    StepKind,
)


# --------------------------------------------------------------------- dublês
class FakeDomain:
    def __init__(self, profile):
        self._profile = profile
        self.calls = 0

    def profile(self, intent):
        self.calls += 1
        return self._profile


class FakeSkills:
    def __init__(self, offers):
        self._offers = list(offers)
        self.calls = 0

    def find(self, capability):
        self.calls += 1
        return [o for o in self._offers if capability in o.capabilities]


class FakeModels:
    def __init__(self, offers):
        self._offers = list(offers)

    def offers(self):
        return list(self._offers)


class FakeAgents:
    def __init__(self, offers):
        self._offers = list(offers)
        self.calls = 0

    def find(self, capability):
        self.calls += 1
        return [o for o in self._offers if capability in o.capabilities]


class FakeEvaluation:
    def __init__(self, criteria):
        self._criteria = list(criteria)

    def criteria(self, intent, domain):
        return list(self._criteria)


class FakeCost:
    def __init__(self, value):
        self._value = value

    def estimate_execution(self, intent):
        return self._value


SOFTWARE = DomainProfile(
    name="software",
    capabilities=("python", "testes"),
    model_capabilities=("code",),
    recommended_tools=("pytest",),
    quality_criteria=(QualityCriterion("código coberto por teste", "test", "domain"),),
)

SKILLS = FakeSkills(
    [
        SkillOffer("python-backend", ("python",), tools=("ruff",)),
        SkillOffer("unit-testing", ("testes",), tools=("pytest",)),
    ]
)

MODELS = FakeModels(
    [
        ModelOffer("modelo-rapido", ("code",), ("routine",)),
        ModelOffer("modelo-profundo", ("code", "reasoning"), ("complex", "critical")),
    ]
)


def intent(complexity, deliverables=("função corrigida",), **kw):
    return PlannerIntent(
        goal="corrigir bug", deliverables=deliverables, complexity=complexity, **kw
    )


def full_planner(**overrides):
    deps = dict(
        domain=FakeDomain(SOFTWARE),
        skills=SKILLS,
        models=MODELS,
        agents=FakeAgents([AgentOffer("qa-security", ("revisao-independente",))]),
        evaluation=FakeEvaluation([QualityCriterion("testes passam", "test", "evaluation")]),
        cost=FakeCost(1000.0),
    )
    deps.update(overrides)
    return ExcellencePlanner(**deps)


# --------------------------------------------------------------------- testes
class SimpleTaskTest(unittest.TestCase):
    def test_simple_task_yields_one_step_without_agents(self):
        agents = FakeAgents([AgentOffer("especialista-python", ("python",))])
        plan = full_planner(agents=agents).plan(intent(Complexity.SIMPLE))

        self.assertEqual(len(plan.steps), 1)
        self.assertIs(plan.steps[0].kind, StepKind.EXECUTE)
        self.assertEqual(plan.agents, ())
        self.assertFalse(any(s.kind is StepKind.REVIEW for s in plan.steps))
        self.assertEqual(plan.effort, "routine")
        # Proporcionalidade: tarefa simples nem consulta o catálogo de agentes.
        self.assertEqual(agents.calls, 0)

    def test_simple_with_several_deliverables_is_still_one_step(self):
        plan = full_planner().plan(intent(Complexity.SIMPLE, deliverables=("a", "b")))
        self.assertEqual(len(plan.steps), 1)

    def test_simple_plan_with_two_steps_is_rejected(self):
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.SIMPLE,
                strategy="x",
                effort="routine",
                steps=(
                    PlannedStep("executar", StepKind.EXECUTE),
                    PlannedStep(
                        "revisar",
                        StepKind.REVIEW,
                        justification=Justification(Gain.QUALITY, "porque sim"),
                    ),
                ),
                excellence_criteria=(QualityCriterion("ok", "rule", "intent"),),
            )


class CriticalTaskTest(unittest.TestCase):
    def test_critical_task_always_has_human_and_independent_review(self):
        plan = full_planner().plan(intent(Complexity.CRITICAL))
        kinds = [s.kind for s in plan.steps]
        self.assertIn(StepKind.HUMAN_APPROVAL, kinds)
        self.assertIn(StepKind.REVIEW, kinds)
        review = next(s for s in plan.steps if s.kind is StepKind.REVIEW)
        self.assertTrue(review.independent)
        self.assertEqual(plan.effort, "critical")
        # Todo passo além do primeiro tem justificativa registrada.
        for step in plan.steps[1:]:
            self.assertIsNotNone(step.justification)

    def test_critical_task_keeps_human_validation_with_no_dependencies(self):
        plan = ExcellencePlanner().plan(intent(Complexity.CRITICAL))
        self.assertIn(StepKind.HUMAN_APPROVAL, [s.kind for s in plan.steps])
        self.assertIn(StepKind.REVIEW, [s.kind for s in plan.steps])

    def test_critical_reviewer_unknown_when_catalog_has_none(self):
        plan = full_planner(agents=FakeAgents([])).plan(intent(Complexity.CRITICAL))
        review = next(s for s in plan.steps if s.kind is StepKind.REVIEW)
        self.assertIsNone(review.agent)
        self.assertIn("revisor independente", [u.item for u in plan.unknowns])

    def test_reviewer_who_also_executes_is_rejected(self):
        why = Justification(Gain.RELIABILITY, "motivo")
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.CRITICAL,
                strategy="x",
                effort="critical",
                steps=(
                    PlannedStep("executar", StepKind.EXECUTE, agent="a"),
                    PlannedStep("revisar", StepKind.REVIEW, agent="a", independent=True, justification=why),
                    PlannedStep("aprovar", StepKind.HUMAN_APPROVAL, justification=why),
                ),
                agents=(AgentAssignment("a", "executar", why),),
                excellence_criteria=(QualityCriterion("ok", "human", "intent"),),
            )

    def test_critical_plan_without_human_step_is_rejected(self):
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.CRITICAL,
                strategy="x",
                effort="critical",
                steps=(PlannedStep("executar", StepKind.EXECUTE),),
                excellence_criteria=(QualityCriterion("ok", "human", "intent"),),
            )


class JustificationTest(unittest.TestCase):
    def test_agent_without_justification_is_rejected(self):
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.COMPLEX,
                strategy="x",
                effort="complex",
                steps=(PlannedStep("executar", StepKind.EXECUTE),),
                agents=(AgentAssignment("especialista", "executar", justification=None),),
                excellence_criteria=(QualityCriterion("ok", "rule", "intent"),),
            )

    def test_extra_step_without_justification_is_rejected(self):
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.COMPLEX,
                strategy="x",
                effort="complex",
                steps=(
                    PlannedStep("executar", StepKind.EXECUTE),
                    PlannedStep("revisar", StepKind.REVIEW),
                ),
                excellence_criteria=(QualityCriterion("ok", "rule", "intent"),),
            )

    def test_blank_justification_is_rejected(self):
        with self.assertRaises(PlanRejected):
            Justification(Gain.QUALITY, "   ")

    def test_complex_single_deliverable_does_not_decompose(self):
        plan = full_planner().plan(intent(Complexity.COMPLEX))
        self.assertEqual(len(plan.steps), 1)
        self.assertEqual(plan.agents, ())

    def test_complex_multi_deliverable_decomposition_is_justified(self):
        plan = full_planner().plan(intent(Complexity.COMPLEX, deliverables=("api", "docs")))
        self.assertEqual(len(plan.steps), 2)
        self.assertIsNotNone(plan.steps[1].justification)

    def test_agent_used_only_when_capability_lacks_skill(self):
        agents = FakeAgents([AgentOffer("dba", ("sql",)), AgentOffer("py", ("python",))])
        domain = FakeDomain(
            DomainProfile(name="dados", capabilities=("python", "sql"))
        )
        plan = full_planner(domain=domain, agents=agents).plan(intent(Complexity.COMPLEX))
        self.assertEqual([a.name for a in plan.agents], ["dba"])
        self.assertIsNotNone(plan.agents[0].justification)

    def test_planning_more_expensive_than_execution_is_rejected(self):
        with self.assertRaises(PlanRejected):
            PlannerPlan(
                complexity=Complexity.SIMPLE,
                strategy="x",
                effort="routine",
                steps=(PlannedStep("executar", StepKind.EXECUTE),),
                excellence_criteria=(QualityCriterion("ok", "rule", "intent"),),
                planning_cost=10.0,
                execution_cost_estimate=1.0,
            )


class UnknownsTest(unittest.TestCase):
    def test_missing_dependencies_appear_as_unknown(self):
        plan = ExcellencePlanner().plan(intent(Complexity.COMPLEX))
        items = {u.item for u in plan.unknowns}
        for expected in ("domínio", "skills", "modelo", "critérios de excelência", "custo de execução"):
            self.assertIn(expected, items)
        self.assertEqual(plan.skills, ())
        self.assertEqual(plan.tools, ())
        self.assertIsNone(plan.model_request.preferred)
        self.assertEqual(plan.model_request.candidates, ())
        self.assertIsNone(plan.execution_cost_estimate)
        # Critérios vêm só do que a intenção declara, com a origem explícita.
        self.assertTrue(plan.excellence_criteria)
        self.assertTrue(all(c.source == "intent" for c in plan.excellence_criteria))

    def test_domain_returning_none_is_unknown(self):
        plan = full_planner(domain=FakeDomain(None)).plan(intent(Complexity.SIMPLE))
        self.assertIn("domínio", {u.item for u in plan.unknowns})
        self.assertEqual(plan.capabilities, ())

    def test_open_questions_are_surfaced_not_answered(self):
        plan = full_planner().plan(
            intent(Complexity.SIMPLE, questions=("qual versão do Python?",))
        )
        self.assertEqual(plan.open_questions, ("qual versão do Python?",))
        self.assertEqual(len(plan.steps), 1)


class NoInventionTest(unittest.TestCase):
    def test_plan_does_not_invent_skill(self):
        domain = FakeDomain(DomainProfile(name="software", capabilities=("python", "rust")))
        plan = full_planner(domain=domain).plan(intent(Complexity.SIMPLE))
        self.assertEqual(plan.skills, ("python-backend",))
        self.assertIn("capacidade 'rust'", {u.item for u in plan.unknowns})

    def test_plan_does_not_invent_model(self):
        domain = FakeDomain(DomainProfile(name="x", model_capabilities=("vision",)))
        plan = full_planner(domain=domain).plan(intent(Complexity.SIMPLE))
        self.assertIsNone(plan.model_request.preferred)
        self.assertEqual(plan.model_request.candidates, ())
        self.assertIn("modelo", {u.item for u in plan.unknowns})

    def test_model_chosen_only_from_catalog(self):
        plan = full_planner().plan(intent(Complexity.CRITICAL))
        offered = {"modelo-rapido", "modelo-profundo"}
        self.assertEqual(plan.model_request.preferred, "modelo-profundo")
        self.assertTrue(set(plan.model_request.candidates) <= offered)
        self.assertEqual(plan.model_request.effort, "critical")

    def test_tools_come_only_from_domain_and_offered_skills(self):
        plan = full_planner().plan(intent(Complexity.SIMPLE))
        self.assertEqual(set(plan.tools), {"pytest", "ruff"})

    def test_planning_cost_never_exceeds_execution(self):
        plan = full_planner(cost=FakeCost(0.5)).plan(intent(Complexity.SIMPLE))
        self.assertLessEqual(plan.planning_cost, plan.execution_cost_estimate)


if __name__ == "__main__":
    unittest.main()
