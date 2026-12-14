"""Orquestração determinística do Excellence Engine.

Integra os módulos existentes sem chamar provedores, instalar ferramentas ou
persistir histórico por conta própria. O chamador decide quando registrar uma
execução e quando autorizar envio externo.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence

from .adaptive_learning import AdaptiveLearning, ExecutionRecord, InMemoryHistory, RecordResult
from .catalog_bridge import RegistryCatalog
from .domain_intelligence import build_default_registry, identify_domains
from .excellence_contracts import (
    Complexity, EffortLevel, EvaluationMethod, ExcellenceCriterion,
    ExcellencePlan, ValidationKind, ValidationStep,
)
from .intent_intelligence import IntentAnalysis, analyze_intent
from .model_registry import DEFAULT_CATALOG_PATH, load_catalog
from .model_router import (
    OK, PerformanceStats, ModelRouter, profile_from_goal,
)
from .skill_composer import Composition, SkillComposer
from .skill_registry import SkillRegistry
from .token_intelligence import OptimizationResult, TokenIntelligence


class InstructionSource(Protocol):
    def load_instructions(self, skill_id: str) -> str: ...


class FileInstructionSource:
    """Lê apenas arquivos <skill_id>.md dentro da pasta de skills configurada."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def load_instructions(self, skill_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", skill_id):
            raise ValueError("identificador de skill inválido")
        path = (self.root / f"{skill_id}.md").resolve()
        if self.root not in path.parents:
            raise ValueError("arquivo de instruções fora da pasta autorizada")
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class PlannerInput:
    intent: IntentAnalysis
    domains: Any
    recommendation: Any
    composition: Composition
    quality_criteria: tuple[dict[str, Any], ...]
    context: dict[str, Any]


@dataclass(frozen=True)
class PlannerOutput:
    strategy: str
    steps: tuple[str, ...]
    required_agents: tuple[str, ...]
    validation_steps: tuple[ValidationStep, ...]
    source: str = "planner"
    unknowns: tuple[dict[str, str], ...] = ()
    suggested_skills: tuple[str, ...] = ()
    suggested_tools: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    quality_criteria: tuple[dict[str, Any], ...] = ()


class LearningHistory:
    """Adapta o histórico do AdaptiveLearning à interface do ModelRouter."""

    def __init__(self, learning: AdaptiveLearning) -> None:
        self.learning = learning

    def stats_for(self, model_id: str, task_type: str) -> Optional[PerformanceStats]:
        rows = [
            row for row in self.learning.history.records()
            if row.model_id == model_id and row.task_category == task_type
            and row.evaluation is not None and row.evaluation.is_measurement
        ]
        if not rows:
            return None
        scores = [row.evaluation.score for row in rows if row.evaluation.score is not None]
        judged = [row for row in rows if row.evaluation.passed is not None]
        success = (
            sum(1 for row in judged if row.evaluation.passed and not row.corrections_needed and not row.late_errors)
            / len(judged)
        ) if judged else None
        return PerformanceStats(
            samples=len(rows),
            mean_score=sum(scores) / len(scores) if scores else None,
            success_rate=success,
            source="histórico local do NEXUS",
        )


class _DomainAdvisor:
    def __init__(self) -> None:
        self.registry = build_default_registry()

    def capabilities_for(self, domain: str) -> Optional[Sequence[str]]:
        if domain not in self.registry:
            return None
        # O domínio publica ferramentas e critérios, não capacidades de modelo.
        return None


def _complexity(value: str) -> Complexity:
    normalized = (value or "").strip().lower()
    if normalized in {"critica", "critical"}:
        return Complexity.CRITICAL
    if normalized in {"complexa", "complex", "intermediaria", "intermediate"}:
        return Complexity.COMPLEX
    return Complexity.SIMPLE


def _effort(value: Complexity) -> EffortLevel:
    if value is Complexity.CRITICAL:
        return EffortLevel.CRITICAL
    if value is Complexity.COMPLEX:
        return EffortLevel.COMPLEX
    return EffortLevel.ROUTINE


def _evaluation_method(method: str | None) -> EvaluationMethod:
    value = (method or "").lower()
    if value in {"revisao_humana", "human", "human_review", "revisao"}:
        return EvaluationMethod.HUMAN
    if value in {"relatorio_externo", "source", "fonte"}:
        return EvaluationMethod.SOURCE
    if value in {"linter", "regra", "rule"}:
        return EvaluationMethod.RULE
    if value in {"validador", "comparacao_objetiva", "test", "teste", "teste_automatizado"}:
        return EvaluationMethod.TEST
    return EvaluationMethod.MODEL_EVALUATOR


def _quality_criteria(domain_label: str, sections: dict[str, Any]) -> list[dict[str, Any]]:
    from . import outcome_benchmark as benchmark

    outcome_type = "software" if domain_label == "desenvolvimento_software" else domain_label
    criteria: list[dict[str, Any]] = []
    try:
        criteria.extend(benchmark.listar_criterios(outcome_type))
    except ValueError:
        pass
    for entry in criteria:
        entry.setdefault("origem", "outcome_benchmark")

    domain_registry = build_default_registry()
    if domain_label in domain_registry:
        spec = domain_registry.get(domain_label)
        existing = {item.get("descricao") for item in criteria}
        for index, description in enumerate(spec.quality_criteria, start=1):
            if description not in existing:
                criteria.append({
                    "id": f"domain_{domain_label}_{index}",
                    "descricao": description,
                    "metodo": "rule",
                    "origem": f"domain_intelligence:{domain_label}",
                })

    for index, raw in enumerate(sections.get("criterios_aceite", []) or [], start=1):
        description = str(raw).strip()
        if description:
            match = re.match(r"([A-Z][A-Z0-9_-]{2,})\s*:", description)
            criterion_id = match.group(1) if match else f"aop_criterio_{index}"
            criteria.append({
                "id": criterion_id,
                "descricao": description,
                "metodo": "test",
                "origem": "AOP:criterios_aceite",
            })
    return criteria


@dataclass
class ExcellenceResult:
    project: str
    goal: str
    intent: IntentAnalysis
    domains: Any
    optimization: OptimizationResult
    recommendation: Any
    composition: Composition
    plan: ExcellencePlan
    planner_status: str
    planner_steps: tuple[str, ...]
    unknowns: tuple[dict[str, str], ...]
    quality_criteria: tuple[dict[str, Any], ...]
    catalog_excluded: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        model = self.recommendation
        model_options = []
        for option in model.options:
            model_options.append({
                "modelo": option.model_id,
                "provedor": option.provider or "desconhecido",
                "papeis": list(option.roles),
                "custo_estimado": option.estimated_cost if option.estimated_cost is not None else "desconhecido",
                "moeda": option.currency or "desconhecido",
                "base_qualidade": list(option.quality_basis),
                "janela_contexto": option.context_window if option.context_window is not None else "desconhecido",
                "fonte": option.source or "desconhecido",
            })
        sections = self.optimization.package.get("sections", {})
        domain_registry = build_default_registry()
        domain_tools = [
            tool for domain in self.domains.domains
            if domain.domain_id in domain_registry
            for tool in domain_registry.get(domain.domain_id).recommended_tools
        ]
        tool_names = list(dict.fromkeys(list(self.composition.tools) + domain_tools))
        skills = [{
            "id": skill.id, "nome": skill.name, "versao": skill.version,
            "tokens": skill.tokens, "ferramentas": list(skill.required_tools),
            "licenca": skill.license, "motivo": skill.reason,
        } for skill in self.composition.skills]
        context_tokens = self.optimization.tokens_after
        skills_tokens = self.composition.total_tokens
        intent_objective = self.intent.objective
        return {
            "projeto": self.project,
            "objetivo": {
                "texto": self.goal,
                "acao": intent_objective.action or "desconhecida",
                "alvo": intent_objective.resolved_object or intent_objective.object or "desconhecido",
                "status": self.intent.status,
                "confianca": self.intent.confidence,
                "complexidade": self.intent.complexity,
                "entregaveis": [item.name for item in self.intent.deliverables],
                "perguntas": [item.question for item in self.intent.questions],
            },
            "estrategia": {
                "nome": self.plan.strategy,
                "complexidade": self.plan.complexity.value,
                "esforco": self.plan.effort.value,
                "etapas": list(self.planner_steps),
            },
            "modelo": {
                "escolhido": model.recommended,
                "status": model.status,
                "estrategia": model.strategy,
                "motivo": model.reason,
                "base": list(model.basis),
                "opcoes": model_options,
                "excluidos_pelo_catalogo": dict(self.catalog_excluded),
            },
            "skills": {
                "selecionadas": skills,
                "conflitos": [asdict(item) for item in self.composition.conflicts],
                "excluidas": dict(self.composition.excluded),
                "dependencias_ausentes": {k: list(v) for k, v in self.composition.missing_dependencies.items()},
            },
            "ferramentas": {
                "exigidas_pelas_skills": list(self.composition.tools),
                "sugeridas_pelo_dominio": tool_names,
            },
            "consumo": {
                "contexto_tokens": context_tokens,
                "skills_tokens": skills_tokens,
                "entrada_total_estimada": context_tokens + skills_tokens,
                "saida_tokens": "desconhecido",
                "orcamento_tokens": self.optimization.package.get("max_tokens", "desconhecido"),
            },
            "criterios_qualidade": list(self.quality_criteria),
            "desconhecido": list(self.unknowns),
            "planner": {
                "status": self.planner_status,
                "estrategia": self.plan.strategy,
                "etapas": list(self.planner_steps),
                "agentes": list(self.plan.required_agents),
                "validacoes": [{"nome": step.name, "tipo": step.kind.value}
                               for step in self.plan.validation_steps],
            },
            "envio": {
                "enviado": False,
                "motivo": "planejamento não envia dados a provedores; o envio requer ação separada e autorização",
            },
            "pronto": bool(
                self.intent.status == "definido"
                and self.optimization.send_allowed
                and self.recommendation.status == OK
                and self.composition.ready
                and self.planner_status == "planner"
            ),
            "contexto": {
                "tokens_antes": self.optimization.tokens_before,
                "tokens_depois": self.optimization.tokens_after,
                "tokens_obrigatorios": self.optimization.mandatory_tokens,
                "envio_permitido_pelo_orcamento": self.optimization.send_allowed,
                "motivo_bloqueio": self.optimization.blocked_reason,
                "omitidos": list(self.optimization.package.get("omitted", [])),
            },
        }





class _IntegratedPlanner:
    """Adapta os catálogos reais do NEXUS ao ExcellencePlanner independente."""

    def __init__(self, engine: "ExcellenceEngine") -> None:
        self.engine = engine

    def plan(self, payload: PlannerInput) -> PlannerOutput:
        from .adaptive import classify_goal
        from .excellence_planner import (
            Complexity as PlannerComplexity, DomainProfile,
            ExcellencePlanner as Planner, ModelOffer, PlannerIntent,
            QualityCriterion as PlannerCriterion, SkillOffer,
        )

        deliverables = tuple(item.name for item in payload.intent.deliverables)
        if not deliverables:
            return PlannerOutput(
                strategy="Aguardando esclarecimento do objetivo",
                steps=("Responder às perguntas em aberto antes de executar.",),
                required_agents=(), validation_steps=(), source="planner_incompleto",
                unknowns=({"item": "entregável", "motivo": "A intenção não identificou entregável suficiente."},),
            )

        complexity = _complexity(payload.intent.complexity)
        planner_complexity = {
            Complexity.SIMPLE: PlannerComplexity.SIMPLE,
            Complexity.COMPLEX: PlannerComplexity.COMPLEX,
            Complexity.CRITICAL: PlannerComplexity.CRITICAL,
        }[complexity]
        intent = PlannerIntent(
            goal=payload.intent.request,
            deliverables=deliverables,
            complexity=planner_complexity,
            questions=tuple(item.question for item in payload.intent.questions),
        )

        registry = build_default_registry()
        matches = payload.domains.domains
        primary = matches[0] if matches else None
        spec = registry.get(primary.domain_id) if primary and primary.domain_id in registry else None
        skill_selection = None
        if spec is not None:
            task_type = classify_goal(payload.intent.request).task_type
            skill_selection = self.engine.skill_registry.select(
                task=task_type, domains=(spec.id,), limit=max(1, len(self.engine.skill_registry))
            )

        capabilities = tuple(dict.fromkeys(
            capability
            for skill in (skill_selection.skills if skill_selection else ())
            for capability in skill.capabilities
        ))
        model_profile = profile_from_goal(payload.intent.request, domain=spec.id if spec else None)
        model_capabilities = tuple(sorted(model_profile.required_capabilities()))
        domain_profile = None
        if spec is not None:
            domain_profile = DomainProfile(
                name=spec.name,
                capabilities=capabilities,
                model_capabilities=model_capabilities,
                recommended_tools=tuple(spec.recommended_tools),
                quality_criteria=tuple(
                    PlannerCriterion(description, "rule", f"domain:{spec.id}")
                    for description in spec.quality_criteria
                ),
            )

        class SkillPort:
            def find(self, capability: str):
                return [
                    SkillOffer(skill.id, tuple(skill.capabilities), tuple(skill.required_tools))
                    for skill in (skill_selection.skills if skill_selection else ())
                    if capability in skill.capabilities
                ]

        catalog = load_catalog(self.engine.catalog_path, now=self.engine.now)
        bridge = RegistryCatalog(catalog, now=self.engine.now)

        class ModelPort:
            def offers(self):
                return [
                    ModelOffer(
                        label=item["model_id"],
                        capabilities=tuple(item["capabilities"] or ()),
                        effort_levels=(),
                    )
                    for item in bridge.list_models()
                ]

        class AgentPort:
            def find(self, capability: str):
                # Nenhum catálogo de agentes especializados conectado: o planner declara Unknown.
                return []

        class EvaluationPort:
            def criteria(self, planner_intent, planner_domain):
                return [
                    PlannerCriterion(
                        str(item.get("descricao", "")),
                        _evaluation_method(item.get("metodo")).value,
                        str(item.get("origem", "outcome_benchmark")),
                    )
                    for item in payload.quality_criteria
                    if item.get("descricao")
                ]

        class CostPort:
            def estimate_execution(self, planner_intent):
                selected = payload.recommendation.recommended
                option = next((item for item in payload.recommendation.options
                               if item.model_id == selected), None)
                return option.estimated_cost if option is not None else None

        advanced = Planner(
            domain=type("DomainPort", (), {
                "profile": lambda _self, _intent: domain_profile
            })(),
            skills=SkillPort(),
            models=ModelPort(),
            agents=AgentPort(),
            evaluation=EvaluationPort(),
            cost=CostPort(),
        )
        result = advanced.plan(intent)

        validations: list[ValidationStep] = []
        for step in result.steps:
            if step.kind.value == "human_approval":
                validations.append(ValidationStep(step.name, ValidationKind.HUMAN))
            elif step.kind.value == "review" and step.independent:
                validations.append(ValidationStep(step.name, ValidationKind.INDEPENDENT_REVIEW))
            for validation in step.validations:
                validations.append(ValidationStep(validation, ValidationKind.AUTOMATED))

        unknowns = tuple({"item": item.item, "motivo": item.reason} for item in result.unknowns)
        criteria = tuple({
            "id": f"planner_{index}",
            "descricao": item.description,
            "metodo": item.method,
            "origem": item.source,
        } for index, item in enumerate(result.excellence_criteria, start=1))
        return PlannerOutput(
            strategy=result.strategy,
            steps=tuple(f"{step.name} ({step.kind.value})" for step in result.steps),
            required_agents=tuple(agent.name for agent in result.agents),
            validation_steps=tuple(validations),
            source="planner",
            unknowns=unknowns,
            suggested_skills=tuple(result.skills),
            suggested_tools=tuple(result.tools),
            required_capabilities=tuple(result.capabilities),
            quality_criteria=criteria,
        )


class ExcellenceEngine:
    def __init__(
        self,
        context: Any,
        *,
        catalog_path: str | Path = DEFAULT_CATALOG_PATH,
        skill_registry: SkillRegistry | None = None,
        instructions: InstructionSource | None = None,
        learning: AdaptiveLearning | None = None,
        planner: Any | None = None,
        now: datetime | None = None,
    ) -> None:
        self.context = context
        self.catalog_path = Path(catalog_path)
        self.skill_registry = skill_registry or SkillRegistry()
        self.instructions = instructions or FileInstructionSource(
            Path(__file__).resolve().parent.parent / "skills"
        )
        self.learning = learning or AdaptiveLearning(InMemoryHistory())
        self.history = LearningHistory(self.learning)
        self.planner = planner
        self.now = now or datetime.now(timezone.utc)
        self.token_intelligence = TokenIntelligence()
        self.skill_composer = SkillComposer(self.skill_registry, self.instructions)

    def enable_integrated_planner(self) -> "ExcellenceEngine":
        """Ativa o planner local com os módulos/catálogos reais já injetados."""
        self.planner = _IntegratedPlanner(self)
        return self

    def plan(self, project: str, goal: str, *, max_tokens: int = 3000,
             strategy: str | None = None, record_metric: bool = True) -> ExcellenceResult:
        """`record_metric=False` planeja sem gravar a métrica de compilação (GET do painel)."""
        if not project or not project.strip():
            raise ValueError("projeto é obrigatório")
        if not goal or not goal.strip():
            raise ValueError("objetivo é obrigatório")

        # O argumento só é repassado quando desliga a métrica: contextos injetados que
        # não conhecem `record_metric` continuam funcionando no caminho padrão.
        compile_kwargs: dict[str, Any] = {"max_tokens": max_tokens}
        if not record_metric:
            compile_kwargs["record_metric"] = False
        package = self.context.compile(project, goal, **compile_kwargs)
        optimization = self.token_intelligence.optimize(package, max_tokens)
        if not optimization.send_allowed:
            raise ValueError(optimization.blocked_reason or "contexto não pode ser enviado")

        intent = analyze_intent(goal)
        domains = identify_domains(goal)
        profile = profile_from_goal(
            goal,
            domain=domains.label,
            complexity=intent.complexity,
            estimated_input_tokens=optimization.tokens_after,
        )
        catalog = load_catalog(self.catalog_path, now=self.now)
        registry_catalog = RegistryCatalog(catalog, now=self.now)
        router = ModelRouter(
            registry_catalog,
            history=self.history,
            domain_advisor=_DomainAdvisor(),
            today=self.now.date(),
        )
        recommendation = router.recommend(profile, strategy=strategy)

        available_tools = None  # ausência de inventário não é tratada como prova de indisponibilidade
        remaining_tokens = max(1, max_tokens - optimization.tokens_after)
        composition = self.skill_composer.compose(
            goal,
            domains=[item.domain_id for item in domains.domains],
            available_tools=available_tools,
            token_budget=remaining_tokens,
        )
        quality = _quality_criteria(domains.label, optimization.package.get("sections", {}))
        complexity = _complexity(intent.complexity)
        unknowns: list[dict[str, str]] = []
        if self.planner is None:
            planner_status = "minimo_provisorio"
            planner_steps = ("Executar a tarefa com o contexto, capacidades e critérios identificados.",)
            unknowns.append({
                "item": "planner",
                "motivo": "Planner avançado ainda não foi conectado ao fluxo principal.",
            })
            strategy_name = recommendation.strategy
            agents: tuple[str, ...] = ()
            validation_steps: list[ValidationStep] = []
            output = PlannerOutput(
                strategy=strategy_name,
                steps=planner_steps,
                required_agents=(),
                validation_steps=(),
                source=planner_status,
            )
        else:
            planner_input = PlannerInput(
                intent=intent, domains=domains, recommendation=recommendation,
                composition=composition, quality_criteria=tuple(quality),
                context=optimization.package,
            )
            output = self.planner.plan(planner_input)
            planner_status = getattr(output, "source", "planner")
            planner_steps = tuple(getattr(output, "steps", ()))
            strategy_name = str(getattr(output, "strategy", recommendation.strategy))
            agents = tuple(getattr(output, "required_agents", ()))
            validation_steps = list(getattr(output, "validation_steps", ()))
            for item in getattr(output, "unknowns", ()):
                if isinstance(item, dict):
                    unknowns.append({"item": str(item.get("item", "desconhecido")), "motivo": str(item.get("motivo", "não informado"))})
                else:
                    unknowns.append({"item": str(getattr(item, "item", "desconhecido")), "motivo": str(getattr(item, "reason", "não informado"))})
            for item in getattr(output, "quality_criteria", ()):
                if isinstance(item, dict) and item.get("descricao"):
                    if not any(existing.get("descricao") == item["descricao"] for existing in quality):
                        quality.append(item)

        if intent.requires_human_validation or complexity is Complexity.CRITICAL:
            if not any(step.kind is ValidationKind.HUMAN for step in validation_steps):
                validation_steps.append(ValidationStep(
                    "Aprovação humana antes de executar ações críticas", ValidationKind.HUMAN
                ))
        if complexity is Complexity.CRITICAL and not any(
            step.kind is ValidationKind.INDEPENDENT_REVIEW for step in validation_steps
        ):
            validation_steps.append(ValidationStep(
                "Revisão independente da entrega crítica", ValidationKind.INDEPENDENT_REVIEW
            ))

        if recommendation.recommended is None:
            unknowns.append({
                "item": "modelo",
                "motivo": recommendation.reason or "Nenhum modelo recomendável no catálogo atual.",
            })
        plan = ExcellencePlan(
            strategy=strategy_name,
            complexity=complexity,
            effort=_effort(complexity),
            suggested_model=recommendation.recommended or "nenhum",
            required_capabilities=tuple(dict.fromkeys(sorted(profile.required_capabilities()) + list(getattr(output, "required_capabilities", ())) if self.planner is not None else sorted(profile.required_capabilities()))),
            suggested_skills=tuple(getattr(output, "suggested_skills", ()) or composition.ids),
            suggested_tools=tuple(dict.fromkeys(list(composition.tools) + list(getattr(output, "suggested_tools", ())))),
            required_agents=agents,
            validation_steps=tuple(validation_steps),
            excellence_criteria=tuple(
                ExcellenceCriterion(
                    description=item["descricao"],
                    method=_evaluation_method(item.get("metodo")),
                ) for item in quality
            ),
        )
        return ExcellenceResult(
            project=project, goal=goal, intent=intent, domains=domains,
            optimization=optimization, recommendation=recommendation,
            composition=composition, plan=plan, planner_status=planner_status,
            planner_steps=planner_steps, unknowns=tuple(unknowns),
            quality_criteria=tuple(quality),
            catalog_excluded=registry_catalog.excluded(),
        )

    def record_outcome(
        self, result: ExcellenceResult, *, execution_id: str, model_id: str,
        outcome: Any, tokens_actual: int | None = None,
        duration_seconds: float | None = None, cost_usd: float | None = None,
        corrections_needed: Sequence[str] = (), late_errors: Sequence[str] = (),
        user_satisfaction: int | None = None, timestamp: str | None = None,
    ) -> RecordResult:
        from .adaptive_learning import Evaluation

        if isinstance(outcome, dict):
            criteria = outcome.get("criterios", [])
            states = [str(item.get("status", "")) for item in criteria if isinstance(item, dict)]
            passed = None if any(value in {"nao_verificado", "pendente_revisao_humana"} for value in states) else (
                all(value == "aprovado" for value in states) if states else None
            )
            measured = [item for item in criteria if isinstance(item, dict) and item.get("status") == "aprovado"]
            score = len(measured) / len(criteria) if criteria else None
            evaluation = Evaluation("benchmark", score, passed, "outcome_benchmark")
        else:
            method = str(getattr(outcome, "method", ""))
            method_map = {
                "revisao_humana": "human_review",
                "teste_automatizado": "automated_test",
                "regra": "rule",
                "fonte": "source",
            }
            evaluation = Evaluation(
                method_map.get(method, method or "unknown"),
                getattr(outcome, "score", None),
                getattr(outcome, "passed", None),
                str(getattr(outcome, "evaluator", "external")),
            )

        consumption = result.to_dict()["consumo"]
        record = ExecutionRecord(
            execution_id=execution_id,
            timestamp=timestamp or datetime.now(timezone.utc).isoformat(),
            project_id=result.project,
            model_id=model_id,
            task_category=result.intent.task.get("task_type", "unknown"),
            task_domain=result.domains.label,
            complexity=result.intent.complexity,
            strategy=result.recommendation.strategy,
            skills_used=tuple(result.composition.ids),
            tools_used=tuple(result.composition.tools),
            tokens_estimated=consumption["entrada_total_estimada"],
            tokens_actual=tokens_actual,
            duration_seconds=duration_seconds,
            cost_usd=cost_usd,
            evaluation=evaluation,
            corrections_needed=tuple(corrections_needed),
            late_errors=tuple(late_errors),
            user_satisfaction=user_satisfaction,
        )
        return self.learning.record(record)


__all__ = [
    "ExcellenceEngine", "ExcellenceResult", "FileInstructionSource",
    "PlannerInput", "PlannerOutput", "LearningHistory",
]
