"""Registro de skills do NEXUS: conhecimento especializado carregado sob demanda.

Uma skill é um pacote de instruções com procedência, licença, versão e verificação de
segurança. O registro guarda apenas METADADOS. `SkillRegistry.select` devolve somente as
skills relevantes para uma tarefa; o catálogo inteiro nunca vai para o contexto do modelo.
Este módulo não executa código de skill, não instala nada e não acessa a rede.

Regras (fail-closed):
- Sem licença OU sem procedência: a qualidade é forçada para ``NOT_EVALUATED`` e a skill
  NÃO é selecionada automaticamente (fica listada em ``Selection.excluded``).
- Status de segurança ``REJECTED``: nunca selecionada.
- Redundância: skills de mesma ``family`` entram uma só vez (a de melhor qualidade e,
  em empate, a de versão mais alta).
- Dependência ausente é informada em ``Selection.missing_dependencies``; dependência
  presente e elegível entra antes da skill que a exige.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum

_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class Quality(str, Enum):
    NOT_EVALUATED = "not_evaluated"
    BASIC = "basic"
    TESTED = "tested"
    REVIEWED = "reviewed"


#: Ordem crescente de qualidade; o índice é o ranking usado na seleção.
QUALITY_ORDER: tuple[Quality, ...] = (Quality.NOT_EVALUATED, Quality.BASIC, Quality.TESTED, Quality.REVIEWED)


class SecurityStatus(str, Enum):
    NOT_VERIFIED = "not_verified"
    VERIFIED = "verified"
    REJECTED = "rejected"


class DuplicateSkillError(ValueError):
    """Uma skill com o mesmo ``id`` já está cadastrada."""


def _normalize(values: Iterable[str], field_name: str) -> tuple[str, ...]:
    if isinstance(values, str):
        raise TypeError(f"{field_name} deve ser uma sequência de textos, não uma string")
    cleaned = (str(v).strip().lower().replace(" ", "-") for v in values)
    return tuple(dict.fromkeys(v for v in cleaned if v))


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    description: str
    version: str
    capabilities: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    provenance: str | None = None
    license: str | None = None
    quality: Quality = Quality.NOT_EVALUATED
    security: SecurityStatus = SecurityStatus.NOT_VERIFIED
    family: str | None = None

    def __post_init__(self) -> None:
        if not _SLUG.match(self.id or ""):
            raise ValueError(f"id de skill inválido: {self.id!r} (use minúsculas, dígitos, '.', '_' ou '-')")
        if not (self.name or "").strip() or not (self.version or "").strip():
            raise ValueError(f"skill {self.id!r}: nome e versão são obrigatórios")
        if not _version_key(self.version):
            raise ValueError(f"skill {self.id!r}: versão sem componentes numéricos: {self.version!r}")

        set_ = object.__setattr__
        set_(self, "capabilities", tuple(c.strip() for c in self.capabilities if c.strip()))
        set_(self, "domains", _normalize(self.domains, "domains"))
        set_(self, "tasks", _normalize(self.tasks, "tasks"))
        set_(self, "depends_on", _normalize(self.depends_on, "depends_on"))
        set_(self, "required_tools", _normalize(self.required_tools, "required_tools"))
        set_(self, "permissions", _normalize(self.permissions, "permissions"))
        set_(self, "quality", Quality(self.quality))
        set_(self, "security", SecurityStatus(self.security))
        set_(self, "provenance", (self.provenance or "").strip() or None)
        set_(self, "license", (self.license or "").strip() or None)
        set_(self, "family", (self.family or "").strip().lower() or None)

        if not self.license or not self.provenance:
            # Sem licença ou procedência, nenhuma avaliação de qualidade se sustenta.
            set_(self, "quality", Quality.NOT_EVALUATED)

    @property
    def ineligibility_reason(self) -> str | None:
        """Motivo pelo qual a skill não pode ser selecionada automaticamente, ou None."""
        if not self.license:
            return "sem licença declarada"
        if not self.provenance:
            return "sem procedência declarada"
        if self.security is SecurityStatus.REJECTED:
            return "reprovada na verificação de segurança"
        return None

    @property
    def quality_rank(self) -> int:
        return QUALITY_ORDER.index(self.quality)


@dataclass
class Selection:
    """Resultado de `SkillRegistry.select`. Só contém o que foi escolhido e o que foi decidido."""

    skills: tuple[Skill, ...] = ()
    #: skill_id -> ids de dependências declaradas que não estão cadastradas.
    missing_dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: skill_id -> ferramentas exigidas que não estão disponíveis (só quando `available_tools` é informado).
    missing_tools: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: skill_id -> motivo pelo qual uma skill relevante ficou de fora.
    excluded: dict[str, str] = field(default_factory=dict)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.skills)


class SkillRegistry:
    def __init__(self, skills: Iterable[Skill] = ()) -> None:
        self._skills: dict[str, Skill] = {}
        for skill in skills:
            self.register(skill)

    def register(self, skill: Skill) -> None:
        if skill.id in self._skills:
            raise DuplicateSkillError(f"skill já cadastrada: {skill.id!r}")
        self._skills[skill.id] = skill

    def get(self, skill_id: str) -> Skill | None:
        return self._skills.get(skill_id)

    def __contains__(self, skill_id: object) -> bool:
        return skill_id in self._skills

    def __len__(self) -> int:
        return len(self._skills)

    def select(
        self,
        *,
        task: str | None = None,
        domains: Iterable[str] = (),
        available_tools: Iterable[str] | None = None,
        limit: int = 5,
    ) -> Selection:
        """Devolve somente as skills relevantes para a tarefa e/ou domínios pedidos.

        Sem ``task`` e sem ``domains`` não há critério: devolve seleção vazia, nunca o catálogo.
        """
        if limit < 1:
            raise ValueError("limit deve ser >= 1")
        wanted_domains = set(_normalize(domains, "domains"))
        task_key = next(iter(_normalize([task], "task")), None) if task else None
        selection = Selection()
        if not wanted_domains and task_key is None:
            return selection

        candidates: list[tuple[int, Skill]] = []
        for skill in sorted(self._skills.values(), key=lambda s: s.id):
            domain_hits = len(set(skill.domains) & wanted_domains)
            task_hit = task_key is not None and task_key in skill.tasks
            if not domain_hits and not task_hit:
                continue
            reason = skill.ineligibility_reason
            if reason is not None:
                selection.excluded[skill.id] = reason
                continue
            candidates.append((2 * domain_hits + (3 if task_hit else 0), skill))

        # Ordem: maior relevância, depois melhor qualidade, depois versão mais alta.
        # A ordenação é estável, então empates seguem o id (ordem alfabética).
        candidates.sort(key=lambda c: (c[0], c[1].quality_rank, _version_key(c[1].version)), reverse=True)

        chosen: list[Skill] = []
        family_owner: dict[str, str] = {}
        for _, skill in candidates:
            if len(chosen) >= limit:
                break
            family = skill.family
            if family is not None and family in family_owner:
                selection.excluded[skill.id] = f"redundante: família {family!r} já coberta por {family_owner[family]!r}"
                continue
            if family is not None:
                family_owner[family] = skill.id
            chosen.append(skill)

        resolved: dict[str, Skill] = {}
        for skill in chosen:
            self._resolve(skill, resolved, set(), selection)

        selection.skills = tuple(resolved.values())
        if available_tools is not None:
            available = set(available_tools)
            for skill in selection.skills:
                absent = tuple(t for t in skill.required_tools if t not in available)
                if absent:
                    selection.missing_tools[skill.id] = absent
        return selection

    def _resolve(self, skill: Skill, resolved: dict[str, Skill], visiting: set[str], selection: Selection) -> bool:
        """Inclui dependências antes da skill. Devolve False se a skill não pode ser usada."""
        if skill.id in resolved:
            return True
        if skill.id in visiting:
            selection.excluded[skill.id] = "ciclo de dependência"
            return False
        visiting.add(skill.id)
        absent: list[str] = []
        ok = True
        for dep_id in skill.depends_on:
            dep = self._skills.get(dep_id)
            if dep is None:
                absent.append(dep_id)
                continue
            reason = dep.ineligibility_reason
            if reason is not None:
                selection.excluded[skill.id] = f"dependência {dep_id!r} não elegível: {reason}"
                ok = False
                break
            if not self._resolve(dep, resolved, visiting, selection):
                selection.excluded.setdefault(skill.id, f"dependência {dep_id!r} não pode ser carregada")
                ok = False
                break
        visiting.discard(skill.id)
        if absent:
            selection.missing_dependencies[skill.id] = tuple(absent)
        if ok:
            resolved[skill.id] = skill
        return ok

