"""Excellence Planner do NEXUS (§3.4, §16 item 1).

Recebe uma intenção **já identificada** e decide, antes de executar: estratégia,
capacidades necessárias, skills e ferramentas, que modelo pedir ao roteador, se
há agentes especializados, que etapas exigem validação e que critérios definem
uma entrega excelente neste caso.

O planner é o maestro: decide, mas não implementa nenhuma das peças. Domínio,
skills, modelos, agentes, avaliação e custo chegam por injeção, através das
interfaces mínimas definidas aqui (``Protocol``). Nenhuma branch ainda não
integrada é importada.

Regras que o próprio tipo ``PlannerPlan`` impõe (um plano que as viola não
chega a existir, é recusado com ``PlanRejected``):

- tarefa simples tem exatamente um passo, sem agente e sem revisão;
- todo passo além do primeiro e todo agente trazem justificativa registrada do
  ganho esperado (qualidade, velocidade ou confiabilidade);
- tarefa crítica tem aprovação humana e uma segunda avaliação independente;
- o custo do planejamento nunca passa do custo estimado da execução.

E as que o planner segue ao montar o plano:

- só usa skill, ferramenta, modelo e agente que os catálogos injetados
  oferecem; o que falta vira ``Unknown``, nunca suposição;
- dependência ausente aparece em ``unknowns`` com o motivo;
- perguntas em aberto da intenção sobem em ``open_questions``, sem resposta
  inventada e sem virar etapa extra.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional, Protocol, Sequence


class PlanRejected(ValueError):
    """Plano que viola uma regra de proporcionalidade, justificativa ou validação."""


# ------------------------------------------------------------------ vocabulário
class Complexity(str, Enum):
    """Mesmo vocabulário de ``excellence_contracts.Complexity`` (branch à parte)."""

    SIMPLE = "simple"
    COMPLEX = "complex"
    CRITICAL = "critical"


#: Nível de esforço por complexidade, no vocabulário de ``EffortLevel``.
EFFORT_BY_COMPLEXITY = {
    Complexity.SIMPLE: "routine",
    Complexity.COMPLEX: "complex",
    Complexity.CRITICAL: "critical",
}

#: Métodos de avaliação aceitos, no vocabulário de ``EvaluationMethod``.
EVALUATION_METHODS = frozenset({"test", "rule", "source", "model_evaluator", "human"})

#: Métodos automatizáveis: anexados como validação do passo, sem criar passo novo.
AUTOMATED_METHODS = frozenset({"test", "rule", "source"})


class Gain(str, Enum):
    """Ganho que justifica um passo, uma revisão ou um agente."""

    QUALITY = "quality"
    SPEED = "speed"
    RELIABILITY = "reliability"


class StepKind(str, Enum):
    EXECUTE = "execute"
    REVIEW = "review"
    HUMAN_APPROVAL = "human_approval"


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlanRejected(f"{name} precisa ser texto não vazio.")
    return value


def _texts(values: Iterable[Any], name: str) -> tuple[str, ...]:
    return tuple(_text(v, name) for v in values)


@dataclass(frozen=True)
class Justification:
    """Por que um passo ou agente existe: o ganho esperado e o motivo."""

    gain: Gain
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.gain, Gain):
            raise PlanRejected("justificativa sem ganho declarado.")
        _text(self.reason, "motivo da justificativa")


@dataclass(frozen=True)
class Unknown:
    """Algo que o plano não sabe. Declarado em vez de preenchido com suposição."""

    item: str
    reason: str


@dataclass(frozen=True)
class QualityCriterion:
    """Critério de entrega excelente. ``source`` diz de onde ele veio."""

    description: str
    method: str
    source: str

    def __post_init__(self) -> None:
        _text(self.description, "descrição do critério")
        if self.method not in EVALUATION_METHODS:
            raise PlanRejected(f"método de avaliação desconhecido: {self.method!r}.")
        _text(self.source, "origem do critério")


# ------------------------------------------------------- entradas e interfaces
@dataclass(frozen=True)
class PlannerIntent:
    """O mínimo que o planner espera da Intent Intelligence."""

    goal: str
    deliverables: tuple[str, ...]
    complexity: Complexity
    questions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.goal, "objetivo")
        deliverables = _texts(self.deliverables, "entregável")
        if not deliverables:
            raise PlanRejected("intenção sem entregável não pode ser planejada.")
        object.__setattr__(self, "deliverables", deliverables)
        if not isinstance(self.complexity, Complexity):
            raise PlanRejected("complexidade da intenção não identificada.")
        object.__setattr__(self, "questions", _texts(self.questions, "pergunta"))


@dataclass(frozen=True)
class DomainProfile:
    """O mínimo que o planner espera da Domain Intelligence."""

    name: str
    capabilities: tuple[str, ...] = ()
    model_capabilities: tuple[str, ...] = ()
    recommended_tools: tuple[str, ...] = ()
    quality_criteria: tuple[QualityCriterion, ...] = ()


@dataclass(frozen=True)
class SkillOffer:
    """Uma skill que o registro de skills oferece de fato."""

    name: str
    capabilities: tuple[str, ...]
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelOffer:
    """Um modelo do catálogo: rótulo, capacidades e níveis de esforço adequados."""

    label: str
    capabilities: tuple[str, ...]
    effort_levels: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentOffer:
    """Um agente especializado disponível."""

    name: str
    capabilities: tuple[str, ...]


class DomainPort(Protocol):
    def profile(self, intent: PlannerIntent) -> Optional[DomainProfile]: ...


class SkillCatalogPort(Protocol):
    def find(self, capability: str) -> Sequence[SkillOffer]: ...


class ModelCatalogPort(Protocol):
    def offers(self) -> Sequence[ModelOffer]: ...


class AgentCatalogPort(Protocol):
    def find(self, capability: str) -> Sequence[AgentOffer]: ...


class EvaluationPort(Protocol):
    def criteria(
        self, intent: PlannerIntent, domain: Optional[DomainProfile]
    ) -> Sequence[QualityCriterion]: ...


class CostPort(Protocol):
    def estimate_execution(self, intent: PlannerIntent) -> Optional[float]: ...


#: Capacidade que o planner procura no catálogo de agentes para a revisão crítica.
INDEPENDENT_REVIEW_CAPABILITY = "revisao-independente"


# ------------------------------------------------------------------- o plano
@dataclass(frozen=True)
class AgentAssignment:
    name: str
    role: str
    justification: Optional[Justification]


@dataclass(frozen=True)
class PlannedStep:
    name: str
    kind: StepKind
    deliverable: Optional[str] = None
    agent: Optional[str] = None
    independent: bool = False
    validations: tuple[str, ...] = ()
    justification: Optional[Justification] = None


@dataclass(frozen=True)
class ModelRequest:
    """O que pedir ao roteador. ``preferred`` só existe se o catálogo oferecer."""

    effort: str
    required_capabilities: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()
    preferred: Optional[str] = None


@dataclass(frozen=True)
class PlannerPlan:
    complexity: Complexity
    strategy: str
    effort: str
    steps: tuple[PlannedStep, ...]
    excellence_criteria: tuple[QualityCriterion, ...]
    capabilities: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    model_request: ModelRequest = field(default_factory=lambda: ModelRequest("routine"))
    agents: tuple[AgentAssignment, ...] = ()
    unknowns: tuple[Unknown, ...] = ()
    open_questions: tuple[str, ...] = ()
    planning_cost: float = 0.0
    execution_cost_estimate: Optional[float] = None

    def __post_init__(self) -> None:
        _text(self.strategy, "estratégia")
        steps = tuple(self.steps)
        if not steps or steps[0].kind is not StepKind.EXECUTE:
            raise PlanRejected("plano precisa começar por um passo de execução.")
        if not self.excellence_criteria:
            raise PlanRejected("plano sem critério de excelência.")
        for step in steps[1:]:
            if step.justification is None:
                raise PlanRejected(
                    f"passo {step.name!r} sem justificativa do ganho esperado."
                )
        for agent in self.agents:
            if agent.justification is None:
                raise PlanRejected(
                    f"agente {agent.name!r} sem justificativa do ganho esperado."
                )
        if self.complexity is Complexity.SIMPLE:
            if len(steps) != 1:
                raise PlanRejected("tarefa simples tem exatamente um passo.")
            if self.agents or any(s.agent for s in steps):
                raise PlanRejected("tarefa simples não recebe agente especializado.")
        if self.complexity is Complexity.CRITICAL:
            if not any(s.kind is StepKind.HUMAN_APPROVAL for s in steps):
                raise PlanRejected("tarefa crítica sem validação humana.")
            if not any(s.kind is StepKind.REVIEW and s.independent for s in steps):
                raise PlanRejected("tarefa crítica sem segunda avaliação independente.")
        executors = {s.agent for s in steps if s.kind is StepKind.EXECUTE and s.agent}
        for step in steps:
            if step.kind is StepKind.REVIEW and step.independent and step.agent in executors:
                raise PlanRejected(
                    f"revisão de {step.agent!r} não é independente: ele também executa."
                )
        if (
            self.execution_cost_estimate is not None
            and self.planning_cost > self.execution_cost_estimate
        ):
            raise PlanRejected("planejamento mais caro que a execução planejada.")


# ----------------------------------------------------------------- o planner
def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


class ExcellencePlanner:
    """Monta um ``PlannerPlan`` proporcional à complexidade da intenção.

    O planner é determinístico e local: não chama modelo, por isso seu custo é
    declarado como zero. Tarefa simples não consulta o catálogo de agentes.
    """

    PLANNING_COST = 0.0

    def __init__(
        self,
        *,
        domain: Optional[DomainPort] = None,
        skills: Optional[SkillCatalogPort] = None,
        models: Optional[ModelCatalogPort] = None,
        agents: Optional[AgentCatalogPort] = None,
        evaluation: Optional[EvaluationPort] = None,
        cost: Optional[CostPort] = None,
    ) -> None:
        self._domain = domain
        self._skills = skills
        self._models = models
        self._agents = agents
        self._evaluation = evaluation
        self._cost = cost

    def plan(self, intent: PlannerIntent) -> PlannerPlan:
        unknowns: list[Unknown] = []
        complexity = intent.complexity
        effort = EFFORT_BY_COMPLEXITY[complexity]

        profile = self._resolve_domain(intent, unknowns)
        capabilities = profile.capabilities if profile else ()
        skills, tools, uncovered = self._resolve_skills(profile, unknowns)
        model_request = self._resolve_model(profile, effort, unknowns)
        criteria = self._resolve_criteria(intent, profile, unknowns)
        validations = _unique(c.method for c in criteria if c.method in AUTOMATED_METHODS)

        agents: list[AgentAssignment] = []
        if complexity is not Complexity.SIMPLE:
            agents = self._resolve_agents(uncovered)

        reviewer: Optional[str] = None
        if complexity is Complexity.CRITICAL:
            executor = agents[0].name if agents else None
            reviewer = self._independent_reviewer(executor, unknowns)
            if reviewer:
                agents.append(
                    AgentAssignment(
                        reviewer,
                        "segunda avaliação independente",
                        Justification(
                            Gain.RELIABILITY,
                            "tarefa crítica: avaliador distinto de quem executou.",
                        ),
                    )
                )

        steps = self._build_steps(intent, validations, agents, reviewer)
        execution_cost = self._resolve_cost(intent, unknowns)

        return PlannerPlan(
            complexity=complexity,
            strategy=self._strategy(intent),
            effort=effort,
            steps=steps,
            excellence_criteria=criteria,
            capabilities=capabilities,
            skills=skills,
            tools=tools,
            model_request=model_request,
            agents=tuple(agents),
            unknowns=tuple(unknowns),
            open_questions=intent.questions,
            planning_cost=self.PLANNING_COST,
            execution_cost_estimate=execution_cost,
        )

    # ------------------------------------------------------------ resolução
    def _resolve_domain(self, intent, unknowns) -> Optional[DomainProfile]:
        if self._domain is None:
            unknowns.append(Unknown("domínio", "Domain Intelligence não injetada."))
            return None
        profile = self._domain.profile(intent)
        if profile is None:
            unknowns.append(Unknown("domínio", "Domain Intelligence não identificou o domínio."))
        return profile

    def _resolve_skills(self, profile, unknowns):
        if self._skills is None:
            unknowns.append(Unknown("skills", "registro de skills não injetado."))
            tools = profile.recommended_tools if profile else ()
            caps = profile.capabilities if profile else ()
            return (), _unique(tools), tuple(caps)
        if profile is None:
            return (), (), ()
        skills: list[str] = []
        tools: list[str] = list(profile.recommended_tools)
        uncovered: list[str] = []
        for capability in profile.capabilities:
            offers = list(self._skills.find(capability))
            if not offers:
                uncovered.append(capability)
                unknowns.append(
                    Unknown(f"capacidade '{capability}'", "nenhuma skill do catálogo a cobre.")
                )
                continue
            skills.append(offers[0].name)
            tools.extend(offers[0].tools)
        return _unique(skills), _unique(tools), tuple(uncovered)

    def _resolve_model(self, profile, effort, unknowns) -> ModelRequest:
        required = tuple(profile.model_capabilities) if profile else ()
        if self._models is None:
            unknowns.append(Unknown("modelo", "catálogo de modelos não injetado."))
            return ModelRequest(effort, required)
        covering = [
            o for o in self._models.offers() if set(required) <= set(o.capabilities)
        ]
        candidates = tuple(o.label for o in covering)
        preferred = next((o.label for o in covering if effort in o.effort_levels), None)
        if not candidates:
            unknowns.append(
                Unknown("modelo", f"nenhum modelo do catálogo cobre {list(required)}.")
            )
        elif preferred is None:
            unknowns.append(
                Unknown("modelo", f"nenhum candidato declara o esforço '{effort}'; o roteador decide.")
            )
        return ModelRequest(effort, required, candidates, preferred)

    def _resolve_criteria(self, intent, profile, unknowns) -> tuple[QualityCriterion, ...]:
        criteria: list[QualityCriterion] = []
        if profile:
            criteria.extend(profile.quality_criteria)
        if self._evaluation is None:
            unknowns.append(
                Unknown("critérios de excelência", "avaliação de resultados não injetada.")
            )
        else:
            criteria.extend(self._evaluation.criteria(intent, profile))
        if not criteria:
            # Único critério que não é suposição: o que a própria intenção pede.
            method = "human" if intent.complexity is Complexity.CRITICAL else "rule"
            criteria = [
                QualityCriterion(f"entregável '{d}' entregue como pedido", method, "intent")
                for d in intent.deliverables
            ]
        return tuple(dict.fromkeys(criteria))

    def _resolve_agents(self, uncovered) -> list[AgentAssignment]:
        if self._agents is None:
            return []
        agents: list[AgentAssignment] = []
        for capability in uncovered:
            offers = list(self._agents.find(capability))
            if offers:
                agents.append(
                    AgentAssignment(
                        offers[0].name,
                        f"cobrir a capacidade '{capability}'",
                        Justification(
                            Gain.QUALITY,
                            f"'{capability}' não tem skill no catálogo; o agente especializado a cobre.",
                        ),
                    )
                )
        return agents

    def _resolve_cost(self, intent, unknowns) -> Optional[float]:
        if self._cost is None:
            unknowns.append(Unknown("custo de execução", "estimador de custo não injetado."))
            return None
        value = self._cost.estimate_execution(intent)
        if value is None:
            unknowns.append(Unknown("custo de execução", "estimador não soube estimar."))
        return value

    # ------------------------------------------------------------ montagem
    @staticmethod
    def _strategy(intent: PlannerIntent) -> str:
        if intent.complexity is Complexity.SIMPLE:
            return "execução direta em um passo"
        if intent.complexity is Complexity.CRITICAL:
            return "execução com segunda avaliação independente e aprovação humana"
        if len(intent.deliverables) > 1:
            return "decomposição por entregável, cada um validado à parte"
        return "execução direta com validação"

    def _build_steps(self, intent, validations, agents, reviewer) -> tuple[PlannedStep, ...]:
        complexity = intent.complexity
        if complexity is Complexity.SIMPLE or len(intent.deliverables) == 1:
            steps = [PlannedStep("executar", StepKind.EXECUTE, validations=validations)]
        else:
            steps = [
                PlannedStep(
                    f"entregar '{d}'",
                    StepKind.EXECUTE,
                    deliverable=d,
                    validations=validations,
                    justification=None if i == 0 else Justification(
                        Gain.RELIABILITY,
                        "entregável distinto, verificado separadamente para isolar falhas.",
                    ),
                )
                for i, d in enumerate(intent.deliverables)
            ]
        executors = [a for a in agents if a.name != reviewer]
        if executors:
            # Um agente que não aparece num passo seria decoração; ele assume o primeiro.
            steps[0] = PlannedStep(
                steps[0].name,
                steps[0].kind,
                deliverable=steps[0].deliverable,
                agent=executors[0].name,
                validations=steps[0].validations,
                justification=steps[0].justification,
            )
        if complexity is Complexity.CRITICAL:
            steps.append(
                PlannedStep(
                    "segunda avaliação independente",
                    StepKind.REVIEW,
                    agent=reviewer,
                    independent=True,
                    justification=Justification(
                        Gain.RELIABILITY,
                        "tarefa crítica: erro não detectado custa mais que a revisão.",
                    ),
                )
            )
            steps.append(
                PlannedStep(
                    "aprovação humana",
                    StepKind.HUMAN_APPROVAL,
                    justification=Justification(
                        Gain.RELIABILITY,
                        "tarefa crítica exige decisão humana antes de valer.",
                    ),
                )
            )
        return tuple(steps)

    def _independent_reviewer(self, executor, unknowns) -> Optional[str]:
        offers = (
            list(self._agents.find(INDEPENDENT_REVIEW_CAPABILITY)) if self._agents else []
        )
        for offer in offers:
            if offer.name != executor:
                return offer.name
        unknowns.append(
            Unknown(
                "revisor independente",
                "nenhum agente de revisão independente disponível; a etapa continua obrigatória.",
            )
        )
        return None
