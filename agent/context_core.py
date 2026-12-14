"""Context Core — a interface interna estável sobre o ContextForge existente.

O NEXUS Core fala com a memória **somente** por aqui. As regras de fronteira
L1 e L3 de ARCHITECTURE.md dizem por quê: o Core não pode
conhecer `sqlite3`, nem o schema, nem montar SQL; e esta camada não faz nenhuma
chamada de rede.

Esta é uma fachada deliberadamente fina. Ela **não** reimplementa nada: delega
para `aop`, `memory`, `storage` e `compiler`, que continuam sendo o código
auditado e testado. O ganho é de acoplamento — o Core passa a depender de uma
assinatura estável em vez de depender da forma interna de cinco módulos.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .aop import compile_aop_context, sync_aop_vault, validate_aop_file
from .compiler import TaskContextCompiler, render_markdown
from .memory import MemoryService
from .storage import Storage


class ContextPort:
    """Operações de projeto, AOP, recuperação, compilação e integridade."""

    def __init__(self, storage: Storage, vault: str | Path | None = None):
        self.storage = storage
        self.vault = Path(vault) if vault else None
        self.memory = MemoryService(storage, vault)

    # ---------------------------------------------------------------- projetos
    def projects(self) -> list[dict[str, Any]]:
        return self.memory.projects()

    def resolve_project(self, project: str) -> dict[str, Any]:
        return self.memory.resolve_project(project)

    def create_project(self, name: str, description: str = "", path: str = "",
                       project_type: str = "workspace") -> dict[str, Any]:
        return self.memory.create_project(name, description, path, project_type=project_type)

    def project_details(self, project: str, limit: int = 50) -> dict[str, Any]:
        return self.memory.project_details(project, limit=limit)

    def identify_project(self, cwd: str | Path, agent: str = "unknown", role: str = "executor") -> dict[str, Any]:
        return self.memory.identify_project(cwd, agent=agent, role=role)

    def contract(self, project: str, role: str = "executor") -> dict[str, Any]:
        return self.memory.get_contract(project, role=role)

    # --------------------------------------------------------------------- AOP
    def validate_contract(self, path: str | Path) -> dict[str, Any]:
        """Inclui `ignored_sections`: o que o parser não reconhece é reportado (R15)."""
        return validate_aop_file(path)

    def sync(self, vault: str | Path | None = None) -> dict[str, Any]:
        """Sincroniza vault → memória. Somente leitura sobre o vault."""
        target = vault or self.vault
        if not target:
            raise ValueError("Nenhum vault configurado para sincronizar")
        return sync_aop_vault(target, self.storage)

    # -------------------------------------------------- recuperação e compilação
    def search(self, query: str, project: str | None = None, kinds: list[str] | None = None,
               limit: int = 10, role: str = "executor") -> list[dict[str, Any]]:
        return self.memory.search(query, project=project, kinds=kinds, limit=limit, role=role)

    def compile(self, project: str, goal: str, role: str = "executor", max_tokens: int = 3000,
                task_id: str | None = None, agent: str = "nexus", record_metric: bool = True) -> dict[str, Any]:
        """`record_metric=False` compila sem gravar a métrica: é o caminho das rotas de leitura."""
        return TaskContextCompiler(self.memory).compile(project, goal, role=role, max_tokens=max_tokens,
                                                        task_id=task_id, agent=agent, record_metric=record_metric)

    @staticmethod
    def render(package: dict[str, Any]) -> str:
        return render_markdown(package)

    def compile_legacy(self, project: str, goal: str, max_tokens: int = 3500) -> dict[str, Any]:
        """Caminho legado (`aop-compile`). Mantido por compatibilidade; ver §2 da auditoria."""
        return compile_aop_context(project, goal, self.storage, max_tokens=max_tokens)

    # ------------------------------------------------- integridade e recuperação
    def integrity(self) -> dict[str, Any]:
        return self.storage.integrity()

    def rebuild(self) -> int:
        """Recuperação após interrupção: reprojeta o banco a partir do log."""
        return self.storage.rebuild_database()

    def backup(self, destination: str | Path, include_vault: bool = True, label: str = "manual") -> dict[str, Any]:
        return self.memory.backup(destination, include_vault=include_vault, label=label)

    @staticmethod
    def verify_backup(path: str | Path) -> dict[str, Any]:
        return MemoryService.verify_backup(path)

    def restore(self, backup_path: str | Path, workspace: str | Path, human: bool = False) -> dict[str, Any]:
        """Exclusiva do humano, e consome uma aprovação registrada. Ver memory.restore."""
        return self.memory.restore(backup_path, workspace, human=human)

    def close(self) -> None:
        self.storage.close()
