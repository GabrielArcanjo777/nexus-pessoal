"""Skill Composer do NEXUS: compõe, por tarefa, skills e ferramentas de domínios diferentes.

Princípios (NEXUS_EXCELLENCE_ENGINE, seção 16, item 7):

* A composição é calculada a cada tarefa, a partir do registro injetado; não existe
  combinação fixa no código. Trocar o registro muda o resultado.
* Só as instruções das skills que passaram por todos os filtros são carregadas, uma a
  uma, até o teto de tokens. Nunca se carrega o catálogo inteiro.
* Skill sem licença ou sem verificação de segurança ``verified`` nunca entra
  automaticamente. Instruções de skill são dado não confiável: são lidas como texto,
  jamais executadas, e não alteram a política do composer.
* Skill redundante (mesmo id, mesma família ou instruções idênticas) entra uma vez.
* Dependência não satisfeita impede a entrada da skill e é informada.
* Conflito entre instruções é detectado e reportado; o composer não escolhe vencedor.
  ``Composition.ready`` fica falso até um humano ou o chamador decidir.

O registro real vive na branch ``feat/skill-registry`` e não é importado aqui: o
composer depende só da interface mínima ``SkillRegistryLike`` abaixo.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Protocol, Sequence, runtime_checkable


# --------------------------------------------------------------------------- interface mínima


@runtime_checkable
class SkillLike(Protocol):
    """Metadados que o composer lê de uma skill. ``conflicts_with`` é opcional (getattr)."""

    id: str
    name: str
    version: str
    domains: Sequence[str]
    tasks: Sequence[str]
    depends_on: Sequence[str]
    required_tools: Sequence[str]
    license: Optional[str]
    security: object  # str ou Enum com ``.value``; só "verified" é aceito
    family: Optional[str]


class SelectionLike(Protocol):
    skills: Sequence[SkillLike]


class SkillRegistryLike(Protocol):
    """O que se espera de um registro de skills: selecionar por domínio/tarefa e buscar por id."""

    def select(
        self,
        *,
        task: Optional[str] = None,
        domains: Iterable[str] = (),
        available_tools: Optional[Iterable[str]] = None,
        limit: int = 5,
    ) -> SelectionLike: ...

    def get(self, skill_id: str) -> Optional[SkillLike]: ...


class InstructionSource(Protocol):
    """Carrega o texto de instruções de uma skill sob demanda.

    Pode oferecer ``instruction_tokens(skill_id) -> int | None`` para que o teto seja
    checado antes de carregar o texto.
    """

    def load_instructions(self, skill_id: str) -> str: ...


# --------------------------------------------------------------------------- resultado


@dataclass(frozen=True)
class ComposedSkill:
    id: str
    name: str
    version: str
    domain: Optional[str]
    reason: str
    tokens: int
    instructions: str
    required_tools: tuple[str, ...]
    license: str


@dataclass(frozen=True)
class Conflict:
    skill_a: str
    skill_b: str
    kind: str  # "instrucao" (diretivas opostas) ou "declarado" (metadado conflicts_with)
    detail: str


@dataclass
class Composition:
    task: str
    domains: tuple[str, ...]
    token_budget: Optional[int]
    skills: tuple[ComposedSkill, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    #: skill_id -> motivo da exclusão
    excluded: dict[str, str] = field(default_factory=dict)
    #: skill_id -> dependências ausentes ou inadmissíveis
    missing_dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: skill_id redundante -> skill_id que ficou
    redundant: dict[str, str] = field(default_factory=dict)
    #: ids cujas instruções foram de fato lidas (prova de carga sob demanda)
    loaded_ids: tuple[str, ...] = ()

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.skills)

    @property
    def total_tokens(self) -> int:
        return sum(s.tokens for s in self.skills)

    @property
    def tools(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for skill in self.skills:
            for tool in skill.required_tools:
                seen.setdefault(tool, None)
        return tuple(seen)

    @property
    def ready(self) -> bool:
        """Falso enquanto houver conflito não decidido."""
        return not self.conflicts


# --------------------------------------------------------------------------- utilidades


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.lower()).strip()


def estimate_tokens(text: str) -> int:
    """Estimativa conservadora e sem dependências: ~4 caracteres por token."""
    return math.ceil(len(text or "") / 4)


# Regras de decomposição da tarefa em domínios. São dicas de faceta, não composições:
# quais skills entram depende inteiramente do registro injetado.
DEFAULT_DOMAIN_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("dashboard", "painel", "kpi"), ("data-analysis", "statistics", "visualization", "ux")),
    (("grafico", "chart", "visualiza", "plot"), ("visualization",)),
    (("estatistic", "statistic", "regressao", "regression"), ("statistics",)),
    (("dados", "data", "metrica", "metric", "csv"), ("data-analysis",)),
    (("interface", "tela", "ux", "usabilidade"), ("ux",)),
    (("rede", "network", "dns", "tcp", "firewall"), ("networking", "security")),
    (("script", "automacao", "automation", "powershell", "bash"), ("scripting", "documentation")),
    (("diagnostic", "troubleshoot"), ("diagnostics", "documentation")),
    (("seguranca", "security", "vulnerab"), ("security",)),
    (("documenta", "readme", "manual"), ("documentation",)),
)

DOMAIN_ORDER: tuple[str, ...] = (
    "data-analysis", "statistics", "visualization", "ux",
    "networking", "scripting", "diagnostics", "security", "documentation",
)


def infer_domains(
    task: str,
    rules: Sequence[tuple[Sequence[str], Sequence[str]]] = DEFAULT_DOMAIN_RULES,
) -> tuple[str, ...]:
    words = re.findall(r"[a-z0-9]+", _fold(task))
    found: list[str] = []
    for keywords, domains in rules:
        if any(w.startswith(k) for w in words for k in keywords):
            for d in domains:
                if d not in found:
                    found.append(d)
    rank = {d: i for i, d in enumerate(DOMAIN_ORDER)}
    return tuple(sorted(found, key=lambda d: (rank.get(d, len(rank)), found.index(d))))


_NEG = re.compile(
    r"^(?:nunca|jamais|never|evite|avoid|nao use|nao usar|do not use|don't use|dont use|must not use|must not)\s+(.+)$"
)
_POS = re.compile(r"^(?:sempre|always|prefira|prefer|use|usar|must use|must)\s+(.+)$")
_LEAD = re.compile(r"^(?:use|usar|utilize|utilizar)\s+")


def extract_directives(instructions: str) -> set[tuple[str, str]]:
    """Diretivas imperativas simples: ('+', objeto) para 'sempre/use', ('-', objeto) para 'nunca/não use'."""
    directives: set[tuple[str, str]] = set()
    for raw in (instructions or "").splitlines():
        line = _fold(raw).lstrip("-*• ").strip()
        for sign, pattern in (("-", _NEG), ("+", _POS)):
            match = pattern.match(line)
            if match:
                obj = _LEAD.sub("", match.group(1))
                obj = re.sub(r"[^\w\s-]", "", obj).strip()
                obj = re.sub(r"\s+", " ", obj)
                if obj:
                    directives.add((sign, obj))
                break
    return directives


def _security_value(skill: SkillLike) -> str:
    value = getattr(skill, "security", None)
    value = getattr(value, "value", value)
    return str(value or "").strip().lower()


def _ineligible(skill: SkillLike) -> Optional[str]:
    if not (getattr(skill, "license", None) or "").strip():
        return "sem licença declarada; nunca entra automaticamente"
    status = _security_value(skill)
    if status != "verified":
        return f"segurança não verificada ({status or 'ausente'}); nunca entra automaticamente"
    return None


# --------------------------------------------------------------------------- composer


class SkillComposer:
    def __init__(
        self,
        registry: SkillRegistryLike,
        instructions: InstructionSource,
        *,
        domain_inferrer: Callable[[str], Sequence[str]] = infer_domains,
        per_domain_limit: int = 3,
        tokenizer: Callable[[str], int] = estimate_tokens,
    ) -> None:
        if per_domain_limit < 1:
            raise ValueError("per_domain_limit deve ser >= 1")
        self._registry = registry
        self._source = instructions
        self._infer = domain_inferrer
        self._limit = per_domain_limit
        self._tokens = tokenizer

    def compose(
        self,
        task: str,
        *,
        domains: Optional[Iterable[str]] = None,
        available_tools: Optional[Iterable[str]] = None,
        token_budget: Optional[int] = None,
    ) -> Composition:
        if token_budget is not None and token_budget < 1:
            raise ValueError("token_budget deve ser >= 1")
        task = (task or "").strip()
        wanted = tuple(dict.fromkeys(d.strip().lower() for d in (domains or ()) if d and d.strip()))
        if not wanted and task:
            wanted = tuple(self._infer(task))
        result = Composition(task=task, domains=wanted, token_budget=token_budget)
        if not task and not wanted:
            return result  # sem critério: nada, nunca o catálogo
        tools = None if available_tools is None else {t.strip().lower() for t in available_tools}

        # 1. Candidatos por domínio, na ordem de domínio; cada id aparece uma vez.
        candidates: list[tuple[SkillLike, Optional[str]]] = []
        seen_ids: set[str] = set()
        queries = [(d,) for d in wanted] or [()]
        for query in queries:
            selection = self._registry.select(
                task=task or None, domains=query, available_tools=available_tools, limit=self._limit
            )
            for skill in getattr(selection, "skills", ()) or ():
                if skill.id in seen_ids:
                    continue
                seen_ids.add(skill.id)
                candidates.append((skill, query[0] if query else None))

        # 2. Admissão: elegibilidade, ferramentas, dependências, redundância, teto.
        admitted: list[ComposedSkill] = []
        admitted_ids: set[str] = set()
        family_owner: dict[str, str] = {}
        text_owner: dict[str, str] = {}
        loaded: list[str] = []
        used = 0

        def check(skill: SkillLike, chain: tuple[str, ...]) -> Optional[str]:
            reason = _ineligible(skill)
            if reason:
                return reason
            if tools is not None:
                missing = [t for t in skill.required_tools if t.strip().lower() not in tools]
                if missing:
                    return "ferramentas indisponíveis: " + ", ".join(missing)
            return None

        def resolve(skill: SkillLike, chain: tuple[str, ...]) -> tuple[list[SkillLike], list[str], dict[str, str]]:
            """Ordem topológica das dependências ainda não admitidas; e o que faltou."""
            order: list[SkillLike] = []
            missing: list[str] = []
            blocked: dict[str, str] = {}
            for dep_id in skill.depends_on:
                if dep_id in admitted_ids or dep_id in chain:
                    if dep_id in chain:
                        missing.append(dep_id)
                        blocked[dep_id] = "dependência circular"
                    continue
                dep = self._registry.get(dep_id)
                if dep is None:
                    missing.append(dep_id)
                    continue
                reason = check(dep, chain)
                if reason:
                    missing.append(dep_id)
                    blocked[dep_id] = reason
                    continue
                sub_order, sub_missing, sub_blocked = resolve(dep, chain + (dep_id,))
                if sub_missing:
                    missing.append(dep_id)
                    blocked[dep_id] = "dependências não satisfeitas: " + ", ".join(sub_missing)
                    blocked.update(sub_blocked)
                    continue
                for item in sub_order + [dep]:
                    if all(item.id != o.id for o in order):
                        order.append(item)
            return order, missing, blocked

        def admit(skill: SkillLike, domain: Optional[str], reason: str) -> Optional[str]:
            """Tenta admitir uma skill já elegível. Devolve motivo de recusa ou None."""
            nonlocal used
            family = (getattr(skill, "family", None) or "").strip().lower()
            if family and family in family_owner:
                result.redundant[skill.id] = family_owner[family]
                return None
            estimate = None
            meta = getattr(self._source, "instruction_tokens", None)
            if callable(meta):
                estimate = meta(skill.id)
            if estimate is not None and token_budget is not None and used + estimate > token_budget:
                return f"excede o teto de tokens ({used}+{estimate} > {token_budget})"
            text = self._source.load_instructions(skill.id) or ""
            loaded.append(skill.id)
            key = _fold(text)
            if key and key in text_owner:
                result.redundant[skill.id] = text_owner[key]
                return None
            cost = self._tokens(text)
            if token_budget is not None and used + cost > token_budget:
                return f"excede o teto de tokens ({used}+{cost} > {token_budget})"
            used += cost
            admitted.append(
                ComposedSkill(
                    id=skill.id,
                    name=getattr(skill, "name", "") or skill.id,
                    version=str(getattr(skill, "version", "")),
                    domain=domain,
                    reason=reason,
                    tokens=cost,
                    instructions=text,
                    required_tools=tuple(skill.required_tools),
                    license=str(skill.license).strip(),
                )
            )
            admitted_ids.add(skill.id)
            if family:
                family_owner[family] = skill.id
            if key:
                text_owner[key] = skill.id
            return None

        for skill, domain in candidates:
            if skill.id in admitted_ids or skill.id in result.redundant:
                continue
            reason = check(skill, ())
            if reason:
                result.excluded[skill.id] = reason
                continue
            deps, missing, blocked = resolve(skill, (skill.id,))
            if missing:
                result.missing_dependencies[skill.id] = tuple(missing)
                detail = "; ".join(f"{d}: {blocked[d]}" if d in blocked else f"{d}: não cadastrada" for d in missing)
                result.excluded[skill.id] = "dependência não satisfeita — " + detail
                continue
            refused = None
            for dep in deps:
                refused = admit(dep, domain, f"dependência de {skill.id}")
                if refused:
                    refused = f"dependência {dep.id} recusada: {refused}"
                    break
            if refused is None:
                why = f"selecionada pelo registro para o domínio '{domain}'" if domain else "selecionada pelo registro para a tarefa"
                refused = admit(skill, domain, why)
            if refused:
                result.excluded[skill.id] = refused

        result.skills = tuple(admitted)
        result.loaded_ids = tuple(loaded)
        result.conflicts = tuple(self._conflicts(admitted))
        return result

    def _conflicts(self, admitted: Sequence[ComposedSkill]) -> list[Conflict]:
        conflicts: list[Conflict] = []
        directives = {s.id: extract_directives(s.instructions) for s in admitted}
        declared: dict[str, set[str]] = {}
        for s in admitted:
            meta = self._registry.get(s.id)
            declared[s.id] = set(getattr(meta, "conflicts_with", ()) or ()) if meta is not None else set()
        for i, a in enumerate(admitted):
            for b in admitted[i + 1:]:
                if b.id in declared[a.id] or a.id in declared[b.id]:
                    conflicts.append(Conflict(a.id, b.id, "declarado", "conflito declarado nos metadados"))
                opposite = sorted(
                    obj for sign, obj in directives[a.id]
                    if ("-" if sign == "+" else "+", obj) in directives[b.id]
                )
                for obj in opposite:
                    conflicts.append(Conflict(a.id, b.id, "instrucao", f"diretivas opostas sobre: {obj}"))
        return conflicts


__all__ = [
    "ComposedSkill",
    "Composition",
    "Conflict",
    "InstructionSource",
    "SkillComposer",
    "SkillLike",
    "SkillRegistryLike",
    "estimate_tokens",
    "extract_directives",
    "infer_domains",
]
