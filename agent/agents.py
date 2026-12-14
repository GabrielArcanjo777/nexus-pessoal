from __future__ import annotations

from dataclasses import asdict, dataclass, field


# Operations an agent can attempt against the memory. Anything not listed for a role is denied.
OPERATIONS = {
    "identify_project", "read_contract", "search", "compile_context", "list_approvals",
    "record_decision", "update_state", "record_evidence", "request_approval",
    "record_task", "complete_task", "write_vault_note", "review_verdict", "remember",
}
# Operations that only a human, through the local CLI, may perform. They are never exposed via MCP.
#: Operacoes recusadas para TODO papel. A §3.1 da Fase 1 exigiu acrescentar
#: write_vault, write_external, deploy, push, spend e delete: escrever na base de
#: conhecimento do humano ou agir para fora nao e decisao de agente nenhum.
#: `publish` entrou com a remocao de SENSITIVE_ACTIONS (D9c): era a unica acao
#: daquela constante que HUMAN_ONLY ainda nao cobria. A lista decorativa saiu, mas
#: a cobertura dela nao podia sair junto.
HUMAN_ONLY = {"approve", "reject", "forget", "restore_backup", "consolidate_import", "edit_contract",
              "write_vault", "write_external", "deploy", "push", "spend", "delete", "publish"}


@dataclass(frozen=True, slots=True)
class AgentRole:
    name: str
    purpose: str
    responsibilities: tuple[str, ...]
    permissions: frozenset[str]
    limits: tuple[str, ...]
    completion_criteria: tuple[str, ...]
    # Relative token share per context-package section.
    context_weights: dict[str, float] = field(default_factory=dict)

    def allows(self, operation: str) -> bool:
        return operation in self.permissions

    def to_dict(self) -> dict:
        data = asdict(self)
        data["permissions"] = sorted(self.permissions)
        return data


READ = {"identify_project", "read_contract", "search", "compile_context", "list_approvals"}

ROLES: dict[str, AgentRole] = {
    "planner": AgentRole(
        name="planner",
        purpose="Transformar o objetivo em um plano verificável dentro do contrato AOP.",
        responsibilities=(
            "Ler o contrato AOP e os requisitos antes de propor qualquer plano.",
            "Dividir o objetivo em tarefas pequenas com critério de aceite observável.",
            "Apontar decisões pendentes e gates HITL que o plano aciona.",
        ),
        permissions=frozenset(READ | {"record_task", "request_approval", "record_decision"}),
        limits=(
            "Não executa alterações em arquivos ou sistemas.",
            "Decisões registradas ficam pendentes de revisão humana.",
        ),
        completion_criteria=(
            "Cada tarefa tem critério de aceite e forma de verificação.",
            "Riscos e gates HITL do plano estão listados.",
        ),
        context_weights={"requisitos": 0.22, "criterios_aceite": 0.16, "decisoes": 0.18, "contexto": 0.14, "restricoes": 0.12, "pendencias": 0.12, "responsabilidades": 0.06},
    ),
    "executor": AgentRole(
        name="executor",
        purpose="Executar tarefas aprovadas respeitando limites e registrar evidências.",
        responsibilities=(
            "Executar somente tarefas dentro de Responsabilidades do AOP.",
            "Registrar evidências reais (comandos, saídas, arquivos) de cada entrega.",
            "Atualizar o estado do projeto ao concluir ou bloquear uma tarefa.",
        ),
        #: `write_vault_note` (D9b): o executor e o unico papel com `record_evidence`
        #: e `update_state`, que sao justamente os caminhos que anexam no vault.
        #: Sem a permissao aqui, aqueles dois caminhos ficariam inalcancaveis.
        permissions=frozenset(READ | {"record_evidence", "update_state", "complete_task", "request_approval", "record_decision", "remember", "write_vault_note"}),
        limits=(
            "Ações sensíveis exigem aprovação humana registrada antes de executar.",
            "Não marca a própria entrega como aceita; isso cabe ao revisor.",
        ),
        completion_criteria=(
            "Evidência registrada para cada critério de aceite tocado.",
            "Estado do projeto atualizado com resultado e próxima ação.",
        ),
        context_weights={"contexto": 0.22, "restricoes": 0.18, "decisoes": 0.18, "requisitos": 0.14, "criterios_aceite": 0.1, "pendencias": 0.1, "responsabilidades": 0.08},
    ),
    "reviewer": AgentRole(
        name="reviewer",
        purpose="Verificar entregas contra critérios de aceite e evidências.",
        responsibilities=(
            "Comparar cada entrega com os critérios de aceite do projeto.",
            "Rejeitar conclusões sem evidência verificável.",
            "Registrar veredito com justificativa.",
        ),
        permissions=frozenset(READ | {"review_verdict", "record_evidence", "request_approval"}),
        limits=(
            "Não altera código nem estado operacional; apenas avalia.",
            "Não aprova operações sensíveis em nome do humano.",
        ),
        completion_criteria=(
            "Veredito registrado para cada entrega revisada.",
            "Falhas e lacunas listadas com referência à evidência.",
        ),
        context_weights={"criterios_aceite": 0.24, "requisitos": 0.2, "evidencias": 0.18, "decisoes": 0.14, "restricoes": 0.1, "contexto": 0.08, "pendencias": 0.06},
    ),
    "documenter": AgentRole(
        name="documenter",
        purpose="Manter a memória e o vault coerentes com o que foi decidido e entregue.",
        responsibilities=(
            "Registrar decisões e estado no vault com fonte, data e classificação.",
            "Marcar informação desatualizada em vez de apagá-la.",
            "Manter o registro de alterações da memória.",
        ),
        #: `request_approval` faltava: o papel feito para escrever no vault nao
        #: conseguia nem pedir a aprovacao humana que o proprio gate exige.
        permissions=frozenset(READ | {"write_vault_note", "update_state", "record_decision", "remember", "request_approval"}),
        limits=(
            "Escreve no vault apenas em modo append; não reescreve nem apaga notas humanas.",
            "Não transforma hipótese em fato: classificação obrigatória.",
        ),
        completion_criteria=(
            "Toda entrada nova tem fonte, data e classificação de confiabilidade.",
            "Registro de alterações atualizado.",
        ),
        context_weights={"decisoes": 0.26, "contexto": 0.2, "pendencias": 0.14, "fontes": 0.14, "requisitos": 0.1, "restricoes": 0.08, "responsabilidades": 0.08},
    ),
}


def get_role(name: str | None) -> AgentRole:
    role = ROLES.get((name or "executor").strip().lower())
    if role is None:
        raise KeyError(f"Papel desconhecido: {name}. Use um de {sorted(ROLES)}")
    return role


def authorize(role_name: str | None, operation: str) -> AgentRole:
    role = get_role(role_name)
    if operation in HUMAN_ONLY:
        raise PermissionError(f"'{operation}' é exclusiva do humano (CLI local); agentes só podem solicitar aprovação.")
    if not role.allows(operation):
        raise PermissionError(f"Papel '{role.name}' não tem permissão para '{operation}'.")
    return role
