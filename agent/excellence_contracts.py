"""Contratos do Excellence Engine do NEXUS (plano mestre, seções 3.1 a 3.4 e 3.12).

Este módulo define apenas tipos de dados e validações: intenção, plano de
excelência e nível de esforço. Não depende de nenhum outro módulo do projeto,
não faz chamadas de rede e não toca no Gateway, no compilador, no banco nem na
interface. A integração com esses componentes é uma etapa posterior.

Dados inválidos levantam ``ExcellenceContractError`` (subclasse de ``ValueError``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class ExcellenceContractError(ValueError):
    """Dado de contrato do Excellence Engine inválido."""


class Complexity(str, Enum):
    """Complexidade estimada da tarefa (seção 3.1: simples, complexa, crítica)."""

    SIMPLE = "simple"
    COMPLEX = "complex"
    CRITICAL = "critical"

    @classmethod
    def _missing_(cls, value):
        """Aceita o vocabulário em português dos outros módulos (intenção, router)."""
        if isinstance(value, str):
            canonical = _COMPLEXITY_ALIASES.get(_fold(value))
            if canonical is not None:
                return cls(canonical)
        return None


def _fold(text: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", text.strip().lower()) if not unicodedata.combining(c))


#: Sinônimos aceitos. "intermediaria" (router) vira "complex": na dúvida sobre
#: risco, o tratamento mais cuidadoso (plano mestre §3.12).
_COMPLEXITY_ALIASES = {
    "simples": "simple",
    "intermediaria": "complex",
    "complexa": "complex",
    "critica": "critical",
}


class EffortLevel(str, Enum):
    """Nível de esforço do plano de execução."""

    ROUTINE = "routine"
    COMPLEX = "complex"
    CRITICAL = "critical"


class EvaluationMethod(str, Enum):
    """Método pelo qual um critério de excelência é verificado (seção 3.12).

    Avaliação por modelo é indício, não verificação; por isso o método
    ``MODEL_EVALUATOR`` existe, mas não substitui ``TEST``, ``RULE``, ``SOURCE``
    ou ``HUMAN``.
    """

    TEST = "test"
    RULE = "rule"
    SOURCE = "source"
    MODEL_EVALUATOR = "model_evaluator"
    HUMAN = "human"


class ValidationKind(str, Enum):
    """Tipo de etapa de validação de um plano."""

    AUTOMATED = "automated"
    INDEPENDENT_REVIEW = "independent_review"
    HUMAN = "human"


@dataclass(frozen=True)
class Constraint:
    """Restrição da solicitação.

    ``explicit`` é True quando o usuário a disse e False quando foi inferida.
    """

    text: str
    explicit: bool

    def __post_init__(self) -> None:
        _require_text(self.text, "texto da restrição")
        _require_bool(self.explicit, "explicit da restrição")


@dataclass(frozen=True)
class Intent:
    """Intenção identificada a partir da solicitação (seção 3.1).

    Uma intenção sem entregável é inválida.
    """

    goal: str
    deliverables: tuple[str, ...]
    complexity: Complexity
    constraints: tuple[Constraint, ...] = ()
    questions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.goal, "objetivo")
        deliverables = _text_tuple(self.deliverables, "entregáveis")
        if not deliverables:
            raise ExcellenceContractError("intenção sem entregável é inválida.")
        object.__setattr__(self, "deliverables", deliverables)
        _require_enum(self.complexity, Complexity, "complexidade")
        object.__setattr__(
            self, "constraints", _typed_tuple(self.constraints, Constraint, "restrições")
        )
        object.__setattr__(self, "questions", _text_tuple(self.questions, "perguntas"))


@dataclass(frozen=True)
class ValidationStep:
    """Etapa de validação prevista no plano."""

    name: str
    kind: ValidationKind

    def __post_init__(self) -> None:
        _require_text(self.name, "nome da etapa de validação")
        _require_enum(self.kind, ValidationKind, "tipo da etapa de validação")


@dataclass(frozen=True)
class ExcellenceCriterion:
    """Critério que define uma entrega excelente, com o método de verificação."""

    description: str
    method: EvaluationMethod

    def __post_init__(self) -> None:
        _require_text(self.description, "descrição do critério de excelência")
        _require_enum(self.method, EvaluationMethod, "método do critério de excelência")


@dataclass(frozen=True)
class ExcellencePlan:
    """Plano de excelência gerado antes da execução (seções 3.1 a 3.4 e 3.12).

    ``suggested_model`` é um rótulo de escolha, não um identificador de modelo
    fixado no código. Plano sem critério de excelência é inválido. Tarefa
    crítica sem etapa de validação humana também é inválida.
    """

    strategy: str
    complexity: Complexity
    effort: EffortLevel
    suggested_model: str
    required_capabilities: tuple[str, ...]
    suggested_skills: tuple[str, ...]
    suggested_tools: tuple[str, ...]
    required_agents: tuple[str, ...]
    validation_steps: tuple[ValidationStep, ...]
    excellence_criteria: tuple[ExcellenceCriterion, ...]

    def __post_init__(self) -> None:
        _require_text(self.strategy, "estratégia")
        _require_enum(self.complexity, Complexity, "complexidade")
        _require_enum(self.effort, EffortLevel, "nível de esforço")
        _require_text(self.suggested_model, "modelo sugerido")
        object.__setattr__(
            self,
            "required_capabilities",
            _text_tuple(self.required_capabilities, "capacidades necessárias"),
        )
        object.__setattr__(
            self, "suggested_skills", _text_tuple(self.suggested_skills, "skills sugeridas")
        )
        object.__setattr__(
            self, "suggested_tools", _text_tuple(self.suggested_tools, "ferramentas sugeridas")
        )
        object.__setattr__(
            self, "required_agents", _text_tuple(self.required_agents, "agentes necessários")
        )
        steps = _typed_tuple(self.validation_steps, ValidationStep, "etapas de validação")
        criteria = _typed_tuple(
            self.excellence_criteria, ExcellenceCriterion, "critérios de excelência"
        )
        if not criteria:
            raise ExcellenceContractError(
                "plano sem critério de excelência é inválido."
            )
        if self.complexity is Complexity.CRITICAL and not any(
            step.kind is ValidationKind.HUMAN for step in steps
        ):
            raise ExcellenceContractError(
                "tarefa crítica sem etapa de validação humana é inválida."
            )
        object.__setattr__(self, "validation_steps", steps)
        object.__setattr__(self, "excellence_criteria", criteria)


def _require_text(value: Any, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ExcellenceContractError(f"{field_name} deve ser um texto não vazio.")


def _require_bool(value: Any, field_name: str) -> None:
    if not isinstance(value, bool):
        raise ExcellenceContractError(f"{field_name} deve ser verdadeiro ou falso.")


def _require_enum(value: Any, enum_type: type[Enum], field_name: str) -> None:
    if not isinstance(value, enum_type):
        raise ExcellenceContractError(
            f"{field_name} deve ser um valor de {enum_type.__name__}."
        )


def _text_tuple(values: Any, field_name: str) -> tuple[str, ...]:
    if isinstance(values, str) or not hasattr(values, "__iter__"):
        raise ExcellenceContractError(f"{field_name} deve ser uma sequência de textos.")
    result = tuple(values)
    for item in result:
        _require_text(item, f"item de {field_name}")
    return result


def _typed_tuple(values: Any, item_type: type, field_name: str) -> tuple[Any, ...]:
    if isinstance(values, str) or not hasattr(values, "__iter__"):
        raise ExcellenceContractError(
            f"{field_name} deve ser uma sequência de {item_type.__name__}."
        )
    result = tuple(values)
    for item in result:
        if not isinstance(item, item_type):
            raise ExcellenceContractError(
                f"itens de {field_name} devem ser {item_type.__name__}."
            )
    return result
