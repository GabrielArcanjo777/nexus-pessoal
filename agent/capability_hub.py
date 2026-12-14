"""Capability Hub do NEXUS: registro descritivo de integrações externas.

Faz duas coisas e só estas:

- descreve cada integração (identificação, capacidades, dependências, tipo de
  autenticação, permissões, licença, riscos e custo);
- dada uma tarefa, lista as integrações que agregam valor e as que estão
  bloqueadas por falta de permissão, de credencial ou de aprovação explícita de escrita.

O que este módulo NÃO faz: não conecta a nada, não executa nada, não lê variáveis
de ambiente nem segredos, não faz chamada de rede e não altera o estado de conexão.
Credenciais entram apenas como nomes lógicos informados pelo chamador; valores nunca passam por aqui.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable

NOT_EVALUATED = "não avaliada"
UNKNOWN_COST = "custo não informado"


class Kind(str, Enum):
    PLUGIN = "plugin"
    MCP = "mcp"
    API = "api"
    LOCAL_TOOL = "ferramenta_local"
    DATABASE = "banco"
    FILESYSTEM = "sistema_de_arquivos"


class Auth(str, Enum):
    NONE = "nenhuma"
    API_KEY = "chave_de_api"
    OAUTH = "oauth"
    LOCAL = "local"


class Permission(str, Enum):
    READ = "leitura"
    WRITE = "escrita"
    NETWORK = "rede"
    FILES_READ = "arquivos_leitura"
    FILES_WRITE = "arquivos_escrita"
    EXECUTE = "execucao"


WRITE_PERMISSIONS = frozenset({Permission.WRITE, Permission.FILES_WRITE})


class ConnectionState(str, Enum):
    # Este módulo só conhece este estado. Conectar é responsabilidade de outra etapa.
    NOT_CONNECTED = "nao_conectado"


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    kind: Kind
    description: str
    capabilities: frozenset[str]
    auth: Auth
    permissions: frozenset[Permission]
    dependencies: tuple[str, ...] = ()
    credential: str | None = None  # nome lógico do segredo, nunca o valor
    license: str | None = None  # None significa não avaliada
    risks: tuple[str, ...] = ()
    cost: str | None = None  # None significa não informado

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise ValueError("Integração sem id")
        if not self.capabilities:
            raise ValueError(f"{self.id}: declare ao menos uma capacidade")
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        object.__setattr__(self, "permissions", frozenset(self.permissions))
        object.__setattr__(self, "dependencies", tuple(self.dependencies))
        object.__setattr__(self, "risks", tuple(self.risks))

    @property
    def license_status(self) -> str:
        return self.license.strip() if self.license and self.license.strip() else NOT_EVALUATED


@dataclass(frozen=True)
class Suggestion:
    integration_id: str
    covers: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class Blocked:
    integration_id: str
    covers: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class TaskPlan:
    task: str
    suggested: tuple[Suggestion, ...]
    blocked: tuple[Blocked, ...]
    unknown_capabilities: tuple[str, ...]  # necessárias e sem nenhuma integração registrada


class CapabilityHub:
    """Registro em memória. Não persiste, não conecta e não consulta o ambiente."""

    def __init__(self) -> None:
        self._integrations: dict[str, Integration] = {}
        self._states: dict[str, ConnectionState] = {}

    def register(self, integration: Integration) -> None:
        """Registra ou atualiza a descrição. O estado de conexão nunca é alterado aqui."""
        if not isinstance(integration, Integration):
            raise TypeError("register espera um Integration")
        self._integrations[integration.id] = integration
        self._states.setdefault(integration.id, ConnectionState.NOT_CONNECTED)

    def get(self, integration_id: str) -> Integration:
        return self._integrations[integration_id]

    def state(self, integration_id: str) -> ConnectionState:
        return self._states[integration_id]

    def integrations(self) -> tuple[Integration, ...]:
        return tuple(self._integrations[key] for key in sorted(self._integrations))

    def __len__(self) -> int:
        return len(self._integrations)

    def __contains__(self, integration_id: object) -> bool:
        return integration_id in self._integrations


def plan_task(
    hub: CapabilityHub,
    task: str,
    needed_capabilities: Iterable[str],
    *,
    granted_permissions: Iterable[Permission] = (),
    available_credentials: Iterable[str] = (),
    approved_write_ids: Iterable[str] = (),
) -> TaskPlan:
    """Lista integrações úteis para a tarefa e as bloqueadas, sem executar nada.

    A correspondência é feita por capacidade declarada, não por interpretação do texto da tarefa.
    Uma integração com permissão de escrita só é sugerida se a escrita estiver concedida
    e se o id da integração estiver em `approved_write_ids` (aprovação explícita).
    """
    needed = frozenset(needed_capabilities)
    granted = frozenset(granted_permissions)
    credentials = frozenset(available_credentials)
    approved = frozenset(approved_write_ids)

    all_integrations = hub.integrations()
    known: frozenset[str] = frozenset().union(*(i.capabilities for i in all_integrations))

    suggested: list[Suggestion] = []
    blocked: list[Blocked] = []
    for integration in all_integrations:
        covers = integration.capabilities & needed
        if not covers:
            continue

        reasons: list[str] = []
        for permission in sorted(integration.permissions, key=lambda p: p.value):
            if permission not in granted:
                reasons.append(f"falta permissão: {permission.value}")
            if permission in WRITE_PERMISSIONS and integration.id not in approved:
                reasons.append("escrita exige aprovação explícita desta integração")
        if integration.credential and integration.credential not in credentials:
            reasons.append(f"falta credencial: {integration.credential}")

        ordered_covers = tuple(sorted(covers))
        if reasons:
            blocked.append(Blocked(integration.id, ordered_covers, tuple(dict.fromkeys(reasons))))
            continue

        warnings: list[str] = []
        if integration.license_status == NOT_EVALUATED:
            warnings.append("licença não avaliada")
        if integration.cost is None:
            warnings.append(UNKNOWN_COST)
        suggested.append(Suggestion(integration.id, ordered_covers, tuple(warnings)))

    suggested.sort(key=lambda s: (-len(s.covers), s.integration_id))
    blocked.sort(key=lambda b: b.integration_id)
    return TaskPlan(
        task=task,
        suggested=tuple(suggested),
        blocked=tuple(blocked),
        unknown_capabilities=tuple(sorted(needed - known)),
    )


__all__ = [
    "Auth",
    "Blocked",
    "CapabilityHub",
    "ConnectionState",
    "Integration",
    "Kind",
    "Permission",
    "Suggestion",
    "TaskPlan",
    "plan_task",
]
