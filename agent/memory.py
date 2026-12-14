from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agents import HUMAN_ONLY, authorize
from .aop import (
    _slug, atomic_write_text, parse_aop_text, project_contract_path, project_registry, render_project_contract,
    set_frontmatter_field, sync_aop_vault, update_aop_section_file,
)
from .governance import InjectionGuard
from .models import Entity
from .retrieval import HybridRetriever, LocalSemanticEmbedding, in_project, project_scope
from .state import StateEngine
from .storage import Storage

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CONFIG_NAME = "contextforge.json"

# D9c: aqui existia `SENSITIVE_ACTIONS`, definida, exportada em `__all__` e nunca
# lida — uma constante que *parecia* o gate de operacoes sensiveis e nao controlava
# nada. Foi removida em vez de ser ligada: o que gateia de fato e `HUMAN_ONLY`,
# imposto em `agents.authorize()`, mais `require_approval` / `_standing_vault_approval`
# nos pontos de chamada. Duas listas para a mesma coisa, uma delas morta, convidam a
# acreditar que uma acao esta barrada por constar da lista errada. A unica acao que
# ela cobria e `HUMAN_ONLY` nao, `publish`, foi movida para la.


def _target_digest(target: str) -> str:
    """Identidade exata do alvo aprovado.

    O alvo gravado passa pelo Redactor, que pode mascarar por engano parte dele
    (um carimbo de 14 dígitos que passa no Luhn vira `[CARTAO]`). Comparar o
    texto gravado com o alvo real então nunca batia, e comparar as versões
    mascaradas deixaria uma aprovação valer para outro alvo com a mesma máscara.
    O digest do alvo real resolve as duas coisas.
    """
    return hashlib.sha256(str(target).encode("utf-8")).hexdigest()


def _same_target(entity: Entity, target: str) -> bool:
    guardado = entity.metadata.get("target_digest")
    if guardado:
        return guardado == _target_digest(target)
    return entity.metadata.get("target") == target  # aprovações anteriores ao digest


class ApprovalRequired(PermissionError):
    def __init__(self, approval: Entity):
        super().__init__(f"Aprovação humana necessária: {approval.id} ({approval.metadata.get('action')} → {approval.metadata.get('target')})")
        self.approval = approval


class WorkspaceInvalido(ValueError):
    """Workspace não informado ou inexistente: nenhum banco é aberto nem criado."""


def load_config(workspace: Path | str | None, vault: Path | str | None = None) -> dict[str, Any]:
    """Resolve workspace e vault pela mesma regra do painel (`serve`). B4 / G-3.

    * **Workspace**: só o informado explicitamente (``--workspace``). Antes caía
      para ``CONTEXTFORGE_WORKSPACE`` e, sem ela, para a pasta do pacote — foi
      assim que um banco vazio podia surgir no checkout de código. Variável de
      ambiente não é aceita: é invisível na linha de comando do cliente MCP e o
      painel não a lê. A pasta precisa existir; erro de digitação não cria banco.
    * **Vault**, em ordem: ``vault`` (``--vault``) > chave ``"vault"`` do
      ``contextforge.json`` do workspace (relativa ao workspace, se relativa) >
      nenhum. ``CONTEXTFORGE_VAULT`` **não** é lida (ADR-007); escrita no vault
      continua dependendo de aprovação humana.
    """
    if workspace is None or str(workspace).strip() == "":
        raise WorkspaceInvalido(
            "mcp-serve exige --workspace explícito (a pasta que contém .ai-agent); "
            "CONTEXTFORGE_WORKSPACE e o diretório corrente não são usados. "
            "Confira antes com `python -m agent doctor --workspace <pasta> --vault <vault>`.")
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise WorkspaceInvalido(f"Workspace inexistente: {root}. Nenhum banco foi criado.")
    config: dict[str, Any] = {}
    path = root / CONFIG_NAME
    if path.exists():
        config.update(json.loads(path.read_text(encoding="utf-8")))
    # O workspace resolvido prevalece sobre qualquer chave "workspace" do arquivo.
    config["workspace"] = str(root)
    if vault is not None:
        config["vault"], config["vault_source"] = str(Path(vault).resolve()), "--vault"
    elif config.get("vault"):
        candidato = Path(config["vault"])
        config["vault"] = str((candidato if candidato.is_absolute() else root / candidato).resolve())
        config["vault_source"] = CONFIG_NAME
    else:
        config["vault"], config["vault_source"] = None, None
    return config


def open_storage(workspace: Path | str) -> Storage:
    """Abre o banco do workspace sem migrar banco com dados (levanta `MigracaoPendente`).

    Banco novo ou vazio continua sendo criado já migrado. Banco com dados só migra
    por `python -m agent migrate`, que faz backup verificado antes.
    """
    data = Path(workspace) / ".ai-agent"
    return Storage(data / "agent.db", data / "events.jsonl", apply_migrations=False)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold()).strip()


class MemoryService:
    """The single write/read surface used by the CLI, the MCP server and tests.

    Every agent operation names the agent (`agent`) and its role; roles are checked against
    `agents.ROLES`. Human-only operations live in methods that require `human=True`, which only
    the local CLI sets.
    """

    def __init__(self, storage: Storage, vault: str | Path | None = None, embedder: LocalSemanticEmbedding | None = None):
        self.storage = storage
        self.vault = Path(vault).resolve() if vault else None
        data_root = Path(storage.data_dir)
        workspace_root = data_root.parent if data_root.name == ".ai-agent" else data_root
        self.managed_vault = workspace_root / "vault"
        self.contract_vault = self.vault or self.managed_vault
        self.state = StateEngine(storage)
        self.retriever = HybridRetriever(storage, embedder)
        self.guard = InjectionGuard()

    # ------------------------------------------------------------------ projects
    def projects(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        return project_registry(self.storage, include_archived=include_archived)

    def create_project(
        self,
        name: str,
        description: str = "",
        path: str = "",
        *,
        project_type: str = "workspace",
    ) -> dict[str, Any]:
        """Create a first-class project shared by every NEXUS area."""
        name = str(name or "").strip()
        description = str(description or "").strip()
        path = str(path or "").strip()
        project_type = str(project_type or "workspace").strip().lower()
        if not name or len(name) > 120 or any(ord(char) < 32 for char in name):
            raise ValueError("O nome do projeto é obrigatório, deve ter até 120 caracteres e não pode conter controles.")
        if len(description) > 4000:
            raise ValueError("A descrição deve ter até 4.000 caracteres.")
        if len(path) > 1000 or any(ord(char) < 32 for char in path):
            raise ValueError("O caminho do projeto é inválido.")
        if project_type not in {"workspace", "software", "research", "cyber", "other"}:
            raise ValueError("Tipo de projeto inválido.")
        slug = _slug(name)
        if not slug or slug == "projeto":
            raise ValueError("O nome precisa gerar um identificador válido.")
        existing = self.projects()
        if any(item["slug"] == slug for item in existing):
            raise ValueError(f"Já existe um projeto com o identificador '{slug}'.")
        if any(slug in {_slug(alias) for alias in item.get("aliases") or []} for item in existing):
            raise ValueError(f"O identificador '{slug}' já está reservado como alias de outro projeto.")
        contract_path = project_contract_path(self.contract_vault, slug)
        if contract_path.exists():
            raise ValueError(f"Já existe um contrato AOP canônico em '{contract_path}'.")
        contract_path.parent.mkdir(parents=True, exist_ok=True)
        contract = render_project_contract(
            name=name, slug=slug, description=description, path=path,
            project_type=project_type,
        )
        # Criação exclusiva: nunca sobrescreve trabalho externo nem uma corrida
        # concorrente. O Markdown nasce antes da projeção e é recuperável com
        # aop-sync mesmo se uma falha interromper esta requisição.
        try:
            with contract_path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(contract)
        except FileExistsError as error:
            raise ValueError(f"Já existe um contrato AOP canônico em '{contract_path}'.") from error
        report = sync_aop_vault(self.contract_vault, self.storage)
        if report["errors"]:
            raise ValueError(
                "O contrato Markdown foi criado, mas a projeção AOP ficou incompleta; "
                f"corrija o contrato e execute aop-sync: {report['errors']}"
            )
        created = next((item for item in self.projects() if item["slug"] == slug), None)
        if created is None:
            raise RuntimeError("O projeto foi salvo, mas não apareceu no registro central.")
        return created

    def _canonical_contract_path(self, project: str) -> Path:
        item = self.resolve_project(project)
        contract = self.get_contract(item["slug"])
        root = self.contract_vault.resolve()
        source = next((
            value.get("source") for value in contract["sections"].values()
            if value.get("source")
        ), None)
        if not source:
            raise ValueError("Projeto sem contrato AOP Markdown canônico; execute aop-sync antes de editar.")
        candidate = (root / source).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise ValueError("Fonte AOP fora do Vault autorizado ou inexistente.")
        return candidate

    def update_project(
        self, project: str, *, name: str | None = None, description: str | None = None,
        path: str | None = None, paths: list[str] | None = None,
        project_type: str | None = None, sources: list[str] | None = None,
        human: bool = False,
    ) -> dict[str, Any]:
        """Edit canonical Markdown and refresh the single SQLite projection."""
        if not human:
            raise PermissionError("Edição de projeto exige operação humana autenticada.")
        item = self.resolve_project(project)
        canonical = self._canonical_contract_path(item["slug"])
        original = canonical.read_text(encoding="utf-8-sig")
        updated = original
        if name is not None:
            name = str(name).strip()
            if not name or len(name) > 120 or any(ord(char) < 32 for char in name):
                raise ValueError("O nome do projeto é obrigatório e deve ter até 120 caracteres.")
            updated = re.sub(r"(?m)^#\s+.+$", "# AOP — " + name, updated, count=1)
        if description is not None:
            if len(str(description)) > 4000:
                raise ValueError("A descrição deve ter até 4.000 caracteres.")
            updated = set_frontmatter_field(updated, "description", str(description).strip())
        if path is not None and paths is not None:
            raise ValueError("Informe path ou paths, não ambos.")
        if path is not None:
            paths = [str(path).strip()] if str(path).strip() else []
        if paths is not None:
            if not isinstance(paths, list) or any(not isinstance(value, str) for value in paths):
                raise ValueError("paths deve ser uma lista de textos.")
            if any(len(value) > 1000 or any(ord(char) < 32 for char in value) for value in paths):
                raise ValueError("Um dos caminhos do projeto é inválido.")
            updated = set_frontmatter_field(updated, "paths", paths)
        if project_type is not None:
            project_type = str(project_type).strip().lower()
            if project_type not in {"workspace", "software", "research", "cyber", "other"}:
                raise ValueError("Tipo de projeto inválido.")
            updated = set_frontmatter_field(updated, "project_type", project_type)
        if sources is not None:
            if not isinstance(sources, list) or any(not isinstance(value, str) for value in sources):
                raise ValueError("sources deve ser uma lista de textos.")
            updated = set_frontmatter_field(updated, "sources", sources)
        checked = parse_aop_text(updated, canonical).validate()
        if not checked["valid"]:
            raise ValueError("; ".join(checked["errors"]))
        atomic_write_text(canonical, updated)
        report = sync_aop_vault(self.contract_vault, self.storage)
        if report["errors"]:
            raise ValueError(f"Edição Markdown gravada, mas projeção AOP incompleta; execute aop-sync: {report['errors']}")
        return self.resolve_project(item["slug"])

    def update_aop_section(self, project: str, section: str, body: str, *, human: bool = False) -> dict[str, Any]:
        if not human:
            raise PermissionError("Edição AOP exige operação humana autenticada.")
        canonical = self._canonical_contract_path(project)
        update_aop_section_file(canonical, section, body)
        report = sync_aop_vault(self.contract_vault, self.storage)
        if report["errors"]:
            raise ValueError(f"Seção Markdown gravada, mas projeção AOP incompleta; execute aop-sync: {report['errors']}")
        return self.get_contract(project)

    def confirm_aop(self, project: str, *, human: bool = False) -> dict[str, Any]:
        """Promote a validated draft; only a separate human operation confirms it."""
        if not human:
            raise PermissionError("Confirmar AOP exige operação humana autenticada.")
        canonical = self._canonical_contract_path(project)
        original = canonical.read_text(encoding="utf-8-sig")
        contract = parse_aop_text(original, canonical)
        if not contract.validate()["valid"]:
            raise ValueError("Contrato AOP inválido; não pode ser confirmado.")
        updated = set_frontmatter_field(original, "aop_status", "confirmed")
        updated = set_frontmatter_field(updated, "aop_version", contract.contract_version + 1)
        atomic_write_text(canonical, updated)
        report = sync_aop_vault(self.contract_vault, self.storage)
        if report["errors"]:
            raise ValueError(f"Confirmação gravada, mas projeção AOP incompleta; execute aop-sync: {report['errors']}")
        return self.get_contract(project)

    def archive_project(self, project: str, *, human: bool = False, reason: str = "") -> dict[str, Any]:
        if not human:
            raise PermissionError("Arquivar projeto exige operação humana autenticada.")
        item = self.resolve_project(project)
        entity = self.storage.get(item["id"])
        metadata = {**entity.metadata, "archived_at": datetime.now(UTC).isoformat(), "archive_reason": reason.strip()}
        updated = self.state.update(entity.id, status="archived", metadata=metadata)
        return next(row for row in project_registry(self.storage, include_archived=True) if row["id"] == updated.id)

    def restore_project(self, project: str, *, human: bool = False) -> dict[str, Any]:
        if not human:
            raise PermissionError("Restaurar projeto exige operação humana autenticada.")
        slug = _slug(project)
        entity = next((
            row for row in self.storage.list("project", status="archived")
            if str(row.metadata.get("project_slug") or _slug(row.title)) == slug
        ), None)
        if entity is None:
            raise KeyError(f"Projeto arquivado não encontrado: {project}")
        metadata = dict(entity.metadata)
        metadata.pop("archived_at", None)
        metadata.pop("archive_reason", None)
        metadata["restored_at"] = datetime.now(UTC).isoformat()
        self.state.update(entity.id, status="active", metadata=metadata)
        return self.resolve_project(slug)

    def project_details(self, project: str, *, limit: int = 50) -> dict[str, Any]:
        item = self.resolve_project(project)
        slug = item["slug"]
        rows = self.storage.list(scope_prefix=project_scope(slug))
        rows = [
            row for row in rows
            if row.kind != "project" and row.status not in {"deleted", "orphaned"}
            and not (row.kind == "task" and row.origin == "aop")
        ]
        rows.sort(key=lambda row: row.updated_at, reverse=True)
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.kind] = counts.get(row.kind, 0) + 1
        contract = self.get_contract(slug)
        return {
            "project": item,
            "aop": {
                "complete": contract["complete"],
                "status": contract["status"],
                "missing_sections": contract["missing_sections"],
                "sections": contract["sections"],
            },
            "counts": counts,
            "total_items": len(rows),
            "items": [
                {
                    "id": row.id, "kind": row.kind, "title": row.title,
                    "status": row.status, "updated_at": row.updated_at,
                    "origin": row.origin, "tags": row.tags,
                    "metadata": {
                        key: row.metadata.get(key)
                        for key in ("area", "domain_id", "next_action", "project_status")
                        if row.metadata.get(key) is not None
                    },
                }
                for row in rows[:max(1, min(limit, 100))]
            ],
        }

    def resolve_project(self, project: str) -> dict[str, Any]:
        slug = _slug(project)
        for item in self.projects():
            if slug == item["slug"] or slug in {_slug(alias) for alias in item.get("aliases") or []}:
                return item
        raise KeyError(f"Projeto desconhecido: {project}. Projetos: {[item['slug'] for item in self.projects()]}")

    def identify_project(self, cwd: str | Path, agent: str = "unknown", role: str = "executor") -> dict[str, Any]:
        authorize(role, "identify_project")
        target = Path(cwd).expanduser()
        target_text = str(target).replace("\\", "/").casefold().rstrip("/")
        best: tuple[int, dict[str, Any]] | None = None
        for item in self.projects():
            for raw in item.get("paths") or []:
                path_text = str(raw).replace("\\", "/").casefold().rstrip("/")
                if target_text == path_text or target_text.startswith(path_text + "/"):
                    if best is None or len(path_text) > best[0]:
                        best = (len(path_text), item)
        if best:
            return {"match": "path", **best[1]}
        name = _slug(target.name)
        for item in self.projects():
            names = {item["slug"], *(_slug(alias) for alias in item.get("aliases") or [])}
            if name in names or any(name.startswith(candidate) and len(candidate) >= 5 for candidate in names):
                return {"match": "name", **item}
        return {"match": None, "cwd": str(target), "projects": [item["slug"] for item in self.projects()]}

    def get_contract(self, project: str, role: str = "executor") -> dict[str, Any]:
        authorize(role, "read_contract")
        item = self.resolve_project(project)
        sections = {}
        facts = self.storage.list("fact", scope=project_scope(item["slug"]))
        # Legacy templates are always last. A synchronized canonical source wins
        # over starter data without deleting its audit history.
        facts.sort(key=lambda fact: (
            fact.origin in {"obsidian", "aop"}, bool(fact.metadata.get("aop_source_id")),
            bool(fact.metadata.get("source_file")), fact.origin != "nexus:aop-template",
        ))
        for fact in facts:
            section = fact.metadata.get("aop_section")
            if section and fact.status not in {"orphaned", "deleted"}:
                sections[section] = {
                    "id": fact.id, "body": fact.body, "source": fact.metadata.get("source_file"),
                    "status": fact.status, "origin": fact.origin,
                    "contract_status": fact.metadata.get("contract_status", "confirmed"),
                    "aop_contract_version": fact.metadata.get("aop_contract_version", 1),
                    "reliability": fact.metadata.get("reliability"),
                    "review": fact.metadata.get("review"),
                    "source_hash": fact.metadata.get("source_hash"),
                    "aop_source_id": fact.metadata.get("aop_source_id"),
                }
        required = {"contexto", "responsabilidades", "requisitos", "hitl"}
        complete = required.issubset(sections)
        section_entities = [self.storage.get(value["id"]) for value in sections.values()]
        is_draft = any(
            entity is not None and entity.metadata.get("contract_status") == "draft"
            for entity in section_entities
        )
        blocked_sections = sorted(
            section for section, value in sections.items()
            if value["review"] in {"quarantined", "rejected"} or value["status"] in {"rejected", "deleted"}
        )
        missing = sorted(required - set(sections))
        mandatory_blocked = sorted(set(blocked_sections) & {"responsabilidades", "requisitos", "hitl"})
        return {
            "project": item,
            "sections": sections,
            "complete": complete,
            "status": "quarantined" if blocked_sections else ("draft" if is_draft else ("complete" if complete else "incomplete")),
            "missing_sections": missing,
            "blocked_sections": blocked_sections,
            "mandatory_blocked_sections": mandatory_blocked,
            "safe_to_compile": complete and not mandatory_blocked,
        }

    # ------------------------------------------------------------------ retrieval
    def search(self, query: str, project: str | None = None, role: str = "executor", kinds: list[str] | None = None, limit: int = 10, include_global: bool = True, include_stale: bool = False,
               persist_vectors: bool = True) -> list[dict[str, Any]]:
        authorize(role, "search")
        slug = self.resolve_project(project)["slug"] if project else None
        hits = self.retriever.search(query, project=slug, include_global=include_global, kinds=kinds, limit=limit, include_stale=include_stale,
                                     persist_vectors=persist_vectors)
        return [{**hit.to_dict(), "body": hit.entity.body[:600]} for hit in hits]

    # ------------------------------------------------------------------ writes
    def _audit_denied(self, agent: str, role: str, operation: str, error: Exception) -> None:
        self.storage.append_event("permission_denied", None, {"agent": agent, "role": role, "operation": operation, "error": str(error)})

    def _guarded(self, agent: str, role: str, operation: str) -> None:
        try:
            authorize(role, operation)
        except PermissionError as error:
            self._audit_denied(agent, role, operation, error)
            raise

    def _find_duplicate(self, slug: str | None, kind: str, title: str, body: str) -> Entity | None:
        key = hashlib.sha256(_normal(f"{kind}|{title}|{body}").encode()).hexdigest()
        pool = self.storage.list(kind=kind, scope_prefix=project_scope(slug)) if slug else self.storage.list(kind=kind, scope="global")
        for entity in pool:
            if entity.metadata.get("content_key") == key and entity.status not in {"deleted", "rejected"}:
                return entity
        embedder = self.retriever.embedder
        query = embedder.embed(f"{title}\n{body}")
        for entity in pool:
            if entity.status in {"deleted", "rejected", "superseded"}:
                continue
            if LocalSemanticEmbedding.similarity(query, embedder.embed(f"{entity.title}\n{entity.body}")) >= 0.95:
                return entity
        return None

    def _create(self, kind: str, project: str | None, title: str, body: str, agent: str, role: str, layer: str, reliability: str, extra: dict[str, Any] | None = None, status: str = "active", task_id: str | None = None, relations: list[str] | None = None) -> dict[str, Any]:
        slug = self.resolve_project(project)["slug"] if project else None
        duplicate = self._find_duplicate(slug, kind, title, body)
        if duplicate:
            self.storage.append_event("duplicate_ignored", duplicate.id, {"agent": agent, "title": title})
            return {"id": duplicate.id, "duplicate": True, "entity": duplicate.to_dict()}
        scope = "global" if layer == "long_term" or not slug else project_scope(slug)
        if layer == "task" and task_id and slug:
            scope = f"{project_scope(slug)}/task/{task_id}"
        flags = [finding.rule for finding in self.guard.scan(body)]
        metadata = {"aop_project": slug, "layer": layer, "reliability": reliability, "created_by": agent, "role": role,
                    "source_date": _today(), "content_key": hashlib.sha256(_normal(f"{kind}|{title}|{body}").encode()).hexdigest(), **(extra or {})}
        if flags:
            metadata["injection_flags"] = flags
            metadata["review"] = "quarantined"
        entity = self.state.create(kind, title, body, scope=scope, origin=f"agent:{agent}", status=status, tags=[tag for tag in (slug, kind, layer) if tag], metadata=metadata, relations=relations or [])
        return {"id": entity.id, "duplicate": False, "entity": entity.to_dict()}

    def remember(self, project: str | None, title: str, body: str, agent: str, role: str = "executor", layer: str = "project", kind: str = "memory", reliability: str = "inferred", task_id: str | None = None) -> dict[str, Any]:
        self._guarded(agent, role, "remember")
        if layer not in {"long_term", "project", "task"}:
            raise ValueError("layer deve ser long_term, project ou task")
        return self._create(kind, project, title, body, agent, role, layer, reliability, task_id=task_id)

    def record_decision(self, project: str, title: str, rationale: str, agent: str, role: str = "executor", supersedes: str | None = None, alternatives: str = "") -> dict[str, Any]:
        self._guarded(agent, role, "record_decision")
        body = rationale + (f"\n\nAlternativas consideradas: {alternatives}" if alternatives else "")
        result = self._create("decision", project, title, body, agent, role, "project", "pending", {"review": "pending", "supersedes": supersedes})
        if supersedes and not result["duplicate"]:
            old = self.storage.get(supersedes)
            if old and old.kind == "decision":
                self.state.update(old.id, status="superseded", metadata={**old.metadata, "superseded_by": result["id"]})
        if not result["duplicate"]:
            self._vault_append(project, "DECISOES.md", "Registro de agentes", result["id"], title, body, agent, role, "pendente")
        return result

    def update_state(self, project: str, summary: str, agent: str, role: str = "executor", status: str = "active", next_action: str = "") -> dict[str, Any]:
        self._guarded(agent, role, "update_state")
        slug = self.resolve_project(project)["slug"]
        body = summary + (f"\n\nPróxima ação: {next_action}" if next_action else "")
        previous = [entity for entity in self.storage.list("state", scope=project_scope(slug)) if entity.metadata.get("layer") == "project" and entity.origin.startswith("agent:") and entity.status == "active"]
        result = self._create("state", slug, f"Estado {_today()} — {agent}", body, agent, role, "project", "inferred", {"project_status": status, "next_action": next_action})
        if not result["duplicate"]:
            for entity in previous:
                self.state.update(entity.id, status="superseded", metadata={**entity.metadata, "superseded_by": result["id"]})
            self._vault_append(slug, "ESTADO.md", "Atualizações de agentes", result["id"], f"Estado {_today()} — {agent}", body, agent, role, "inferido")
        return result

    def record_evidence(self, project: str, description: str, agent: str, role: str = "executor", task_id: str | None = None, command: str = "", result: str = "", passed: bool | None = None) -> dict[str, Any]:
        self._guarded(agent, role, "record_evidence")
        body = description + (f"\n\nComando: `{command}`" if command else "") + (f"\nResultado: {result[:2000]}" if result else "")
        output = self._create("evidence", project, description[:120], body, agent, role, "task" if task_id else "project", "confirmed" if passed else "inferred",
                              {"command": command, "passed": passed, "task_id": task_id}, task_id=task_id, relations=[task_id] if task_id else [])
        if not output["duplicate"]:
            self._vault_append(project, "ESTADO.md", "Evidências registradas", output["id"], description[:120], body, agent, role, "confirmado" if passed else "inferido")
        return output

    def record_task(self, project: str, title: str, agent: str, role: str = "planner", acceptance: str = "") -> dict[str, Any]:
        self._guarded(agent, role, "record_task")
        return self._create("task", project, title, acceptance or "Sem critério de aceite informado.", agent, role, "project", "inferred", {"acceptance": acceptance}, status="open")

    def complete_task(self, task_id: str, agent: str, role: str = "executor", evidence_id: str | None = None) -> dict[str, Any]:
        self._guarded(agent, role, "complete_task")
        task = self.state.require(task_id, "task")
        if not evidence_id:
            raise ValueError("Concluir tarefa exige evidence_id de uma evidência registrada.")
        evidence = self.state.require(evidence_id, "evidence")
        updated = self.state.update(task.id, status="completed", metadata={**task.metadata, "completed_by": agent, "evidence_id": evidence.id, "review": "pending"}, relations=list(dict.fromkeys(task.relations + [evidence.id])))
        return {"id": updated.id, "status": updated.status}

    def review_verdict(self, entity_id: str, accepted: bool, notes: str, agent: str, role: str = "reviewer") -> dict[str, Any]:
        self._guarded(agent, role, "review_verdict")
        entity = self.state.require(entity_id)
        if entity.metadata.get("created_by") == agent:
            raise PermissionError("Revisor não pode aprovar a própria entrega.")
        updated = self.state.update(entity.id, metadata={**entity.metadata, "review_verdict": "accepted" if accepted else "rejected", "review_notes": notes, "reviewed_by": agent})
        return {"id": updated.id, "verdict": updated.metadata["review_verdict"]}

    # ------------------------------------------------------------------ approvals (HITL)
    def request_approval(self, project: str | None, action: str, target: str, reason: str, agent: str, role: str = "executor", payload: dict[str, Any] | None = None) -> dict[str, Any]:
        self._guarded(agent, role, "request_approval")
        # D9: a aprovação vale para o par (agente, papel) que o humano viu no pedido.
        # Por isso o pedido pendente de um agente não é devolvido a outro: cada agente
        # aparece na fila com o próprio nome, que é a informação que o humano usa ao decidir.
        existing = next((entity for entity in self.storage.list("approval")
                         if entity.metadata.get("action") == action and _same_target(entity, target)
                         and entity.metadata.get("approved_for_agent") == agent
                         and entity.metadata.get("approved_for_role") == role
                         and entity.status == "pending"), None)
        if existing:
            return {"id": existing.id, "status": existing.status, "duplicate": True}
        slug = self.resolve_project(project)["slug"] if project else None
        entity = self.state.create("approval", f"Aprovação: {action} → {target}", reason, scope=project_scope(slug) if slug else "global", origin=f"agent:{agent}", status="pending",
                                   tags=["hitl", action], metadata={"action": action, "target": target, "target_digest": _target_digest(target),
                                                                    "requested_by": agent, "role": role,
                                                                    "approved_for_agent": agent, "approved_for_role": role,
                                                                    "payload": payload or {}, "aop_project": slug, "reliability": "pending"})
        return {"id": entity.id, "status": "pending", "duplicate": False}

    def list_approvals(self, status: str | None = "pending", role: str = "executor") -> list[dict[str, Any]]:
        authorize(role, "list_approvals")
        return [{"id": entity.id, "status": entity.status, "action": entity.metadata.get("action"), "target": entity.metadata.get("target"),
                 "reason": entity.body, "requested_by": entity.metadata.get("requested_by"), "project": entity.metadata.get("aop_project"),
                 # D9: para quem a aprovação vale. Sem isto o humano não vê que está
                 # decidindo por um par (agente, papel), e não por um arquivo só.
                 "approved_for_agent": entity.metadata.get("approved_for_agent"),
                 "approved_for_role": entity.metadata.get("approved_for_role"),
                 "decided_by": entity.metadata.get("decided_by"), "created_at": entity.created_at}
                for entity in self.storage.list("approval") if status is None or entity.status == status]

    def decide_approval(self, approval_id: str, approved: bool, decided_by: str, reason: str = "", human: bool = False) -> dict[str, Any]:
        if not human:
            raise PermissionError("Somente o humano, pela CLI local, decide aprovações.")
        entity = self.state.require(approval_id, "approval")
        if entity.status != "pending":
            raise ValueError(f"{approval_id} já está {entity.status}")
        updated = self.state.update(entity.id, status="approved" if approved else "rejected", metadata={**entity.metadata, "decided_by": decided_by, "decision_reason": reason, "decided_at": datetime.now(UTC).isoformat()})
        return {"id": updated.id, "status": updated.status}

    def require_approval(self, action: str, target: str, agent: str, reason: str, project: str | None = None) -> Entity:
        # A decisão humana vale somente para o agente e o papel exibidos no pedido.
        # Não permitir que uma aprovação de outro agente/role seja herdada.
        for entity in self.storage.list("approval"):
            if (entity.metadata.get("action") == action
                    and _same_target(entity, target)
                    and entity.metadata.get("approved_for_agent") == agent
                    and entity.metadata.get("approved_for_role") == "executor"
                    and entity.status == "approved"
                    and not entity.metadata.get("consumed")):
                return entity
        request = self.request_approval(project, action, target, reason, agent, role="executor")
        raise ApprovalRequired(self.state.require(request["id"]))

    def _consume(self, approval: Entity) -> None:
        self.state.update(approval.id, metadata={**approval.metadata, "consumed": True, "consumed_at": datetime.now(UTC).isoformat()})

    def forget(self, entity_id: str, human: bool = False, reason: str = "") -> dict[str, Any]:
        """Soft delete: marks the entity deleted after a human-approved request. History stays in versions/events."""
        if not human:
            raise PermissionError("forget é exclusiva do humano.")
        approval = self.require_approval("forget", entity_id, "human-cli", reason or f"Remover {entity_id} da memória ativa")
        entity = self.state.require(entity_id)
        self.state.update(entity.id, status="deleted", metadata={**entity.metadata, "deleted_reason": reason, "approval_id": approval.id})
        self._consume(approval)
        return {"id": entity_id, "status": "deleted", "approval": approval.id}

    # ------------------------------------------------------------------ vault write-back (append-only)
    def _project_folder(self, project: str) -> Path | None:
        if not self.vault:
            return None
        item = self.resolve_project(project)
        source = item.get("source_file")
        return (self.vault / source).parent if source else None

    def _standing_vault_approval(self, target: str, agent: str, role: str) -> Entity | None:
        """Aprovação humana vigente para este agente, neste papel, escrever neste arquivo.

        É **permanente**, não por escrita: pedir confirmação a cada decisão registrada
        tornaria o recurso inutilizável e empurraria o usuário a desligar o gate — que é
        o pior resultado possível. O humano aprova uma vez e pode rejeitar para fechar
        de novo.

        D9: antes era permanente **só por arquivo**. O humano aprovava olhando o agente
        "A" e um agente "B-DESCONHECIDO" escrevia com a mesma aprovação, porque o
        casamento era apenas pelo caminho. Agora o par (agente, papel) gravado no pedido
        também tem de casar; aprovação antiga, sem esses campos, não casa com ninguém —
        falha fechada, de propósito.
        """
        for entidade in self.storage.list("approval"):
            if (entidade.metadata.get("action") == "write_vault"
                    and entidade.metadata.get("target") == target
                    and entidade.metadata.get("approved_for_agent") == agent
                    and entidade.metadata.get("approved_for_role") == role
                    and entidade.status == "approved"):
                return entidade
        return None

    def _vault_append(self, project: str, filename: str, section: str, entity_id: str, title: str, body: str, agent: str, role: str, tag: str) -> dict[str, Any]:
        folder = self._project_folder(project)
        if folder is None or not folder.exists():
            return {"written": False, "reason": "sem vault configurado"}
        path = folder / filename
        alvo = str(path.relative_to(self.vault))

        # D9b: `write_vault_note` era permissão morta — declarada em OPERATIONS e nas
        # permissões do `documenter`, e nunca passada a `authorize()`. Aqui o papel
        # passa a ser dimensão real. `write_vault` continua em HUMAN_ONLY, recusado a
        # todo papel: quem distingue papéis é `write_vault_note`.
        # A recusa não aborta a operação que chamou — a entidade já foi registrada na
        # memória e o vault é o efeito colateral —, mas fica na trilha de auditoria.
        try:
            authorize(role, "write_vault_note")
        except PermissionError as erro:
            self._audit_denied(agent, role, "write_vault_note", erro)
            return {"written": False, "reason": str(erro), "file": alvo}

        # R3: o README prometia "gravações aprovadas no vault" e não havia aprovação
        # nenhuma. Qualquer agente MCP conectado escrevia na base de conhecimento do
        # humano sem prompt. A entidade continua sendo registrada na memória; o que
        # passa a exigir aprovação é o efeito colateral no vault.
        aprovacao = self._standing_vault_approval(alvo, agent, role)
        if aprovacao is None:
            pedido = self.request_approval(project, "write_vault", alvo,
                                           f"Anexar registros de agente a {alvo}", agent, role)
            self.storage.append_event("vault_append_deferred", entity_id,
                                      {"file": alvo, "approval": pedido["id"], "agent": agent})
            return {"written": False, "reason": "aguardando aprovação humana", "approval": pedido["id"], "file": alvo}

        existing = path.read_text(encoding="utf-8") if path.exists() else f"# {filename.removesuffix('.md').title()}\n"
        if f"cf:{entity_id}" in existing:
            return {"written": False, "reason": "já anexado", "file": alvo}
        safe_body = self.storage.redactor.redact(body).strip()
        block = (f"\n### {self.storage.redactor.redact(title)} [{tag}]\n<!-- cf:{entity_id} -->\n"
                 f"- Data: {_today()}\n- Fonte: agente `{agent}` (papel {role}) via ContextForge\n- Classificação: {tag}\n\n{safe_body}\n")
        heading = f"## {section}"
        with path.open("a", encoding="utf-8") as stream:
            if heading not in existing:
                stream.write(("" if existing.endswith("\n") else "\n") + f"\n{heading}\n\n> Entradas adicionadas por agentes. Revise e reclassifique; o ContextForge mantém o vínculo pelo marcador `cf:`.\n")
            stream.write(block)
        self.storage.append_event("vault_appended", entity_id,
                                  {"file": alvo, "agent": agent, "approval": aprovacao.id})
        return {"written": True, "file": alvo, "approval": aprovacao.id}

    # ------------------------------------------------------------------ backup / restore
    def backup(self, destination: str | Path, include_vault: bool = True, label: str = "manual") -> dict[str, Any]:
        # Sem sequência longa de dígitos: `AAAAMMDD-HHMMSS` passava no Luhn em ~1 a
        # cada 10 horários e o Redactor gravava o caminho como `[CARTAO]`.
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        base = Path(destination) / f"{stamp}-{label}"
        base.parent.mkdir(parents=True, exist_ok=True)
        # B5: dois backups com o mesmo rótulo no mesmo segundo colidiam. Sufixo
        # curto (`-2`, `-3`...), nunca contador longo, pelo mesmo motivo do carimbo.
        # `mkdir(exist_ok=False)` é atômico: dois processos nunca ficam com a mesma pasta.
        for ordem in range(1, 1000):
            target = base if ordem == 1 else base.with_name(f"{base.name}-{ordem}")
            try:
                target.mkdir(exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(f"Já existem 999 backups {base.name} neste segundo em {base.parent}")
        if getattr(self.storage, "backend", "sqlite") == "postgres":
            target.rmdir()
            raise RuntimeError("Com PostgreSQL o backup é feito por pg_dump: scripts/backup_postgres.sh.")
        db_copy = target / "agent.db"
        destination_db = sqlite3.connect(db_copy)
        with destination_db:
            self.storage.connection.backup(destination_db)
        destination_db.close()
        shutil.copy2(self.storage.event_path, target / "events.jsonl") if self.storage.event_path.exists() else None
        files = {"agent.db": db_copy, "events.jsonl": target / "events.jsonl"}
        if include_vault and self.vault and self.vault.exists():
            archive = target / "vault.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for path in self.vault.rglob("*"):
                    if path.is_file() and ".trash" not in path.parts:
                        bundle.write(path, path.relative_to(self.vault).as_posix())
            files["vault.zip"] = archive
        manifest = {"created_at": datetime.now(UTC).isoformat(), "label": label, "entities": len(self.storage.list()),
                    "files": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items() if path.exists()}}
        (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.storage.append_event("backup_created", None, {"path": str(target), "entities": manifest["entities"]})
        return {"path": str(target), **manifest}

    @staticmethod
    def verify_backup(path: str | Path) -> dict[str, Any]:
        folder = Path(path)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        problems = [name for name, digest in manifest["files"].items() if not (folder / name).exists() or hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest]
        banco = folder / "agent.db"
        if not banco.is_file():
            # Antes, `sqlite3.connect` criava um agent.db vazio dentro do backup.
            return {"ok": False, "integrity": "missing", "entities": 0, "hash_mismatch": problems or ["agent.db"]}
        connection = sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True)
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        entities = connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        connection.close()
        return {"ok": not problems and check == "ok", "integrity": check, "entities": entities, "hash_mismatch": problems}

    def restore(self, backup_path: str | Path, workspace: str | Path, human: bool = False) -> dict[str, Any]:
        """Replaces the live database with a verified backup, after a human-approved request.

        The current state is backed up first, so a restore can itself be undone.
        """
        if not human:
            raise PermissionError("restore é exclusiva do humano.")
        backup_path = Path(backup_path)
        verification = self.verify_backup(backup_path)
        if not verification["ok"]:
            raise ValueError(f"Backup inválido: {verification}")
        approval = self.require_approval("restore_backup", str(backup_path), "human-cli", f"Restaurar memória a partir de {backup_path}")
        safety = self.backup(Path(workspace) / ".ai-agent" / "backups", include_vault=False, label="pre-restore")
        self._consume(approval)
        data = Path(workspace) / ".ai-agent"
        self.storage.close()
        for suffix in ("-wal", "-shm"):
            stale = data / f"agent.db{suffix}"
            if stale.exists():
                stale.unlink()
        shutil.copy2(backup_path / "agent.db", data / "agent.db")
        if (backup_path / "events.jsonl").exists():
            shutil.copy2(backup_path / "events.jsonl", data / "events.jsonl")
        expirados, liberadas = self._neutralize_in_flight(data)
        return {"restored_from": str(backup_path), "safety_backup": safety["path"], "approval": approval.id,
                "entities": verification["entities"], "prepared_contexts_expired": expirados,
                "conversations_released": liberadas}

    @staticmethod
    def _neutralize_in_flight(data: Path) -> tuple[list[str], list[str]]:
        """Um backup guarda o estado de antes de envios que já aconteceram.

        Pacote que estava `prepared` ou `claimed` no backup pode já ter sido
        enviado depois dele; revivê-lo permitiria replay e cobrança dupla. Por
        isso todo pacote em aberto vira `expired`, e conversa travada em
        `sending` (envio que estava em curso no instante do backup) volta a
        `open`. As transições ficam no histórico com evento próprio.
        """
        # Sem migrar: um backup de schema antigo é migrado só pelo comando `migrate`.
        restored = Storage(data / "agent.db", data / "events.jsonl", apply_migrations=False, defer_migrations=True)
        expirados: list[str] = []
        liberadas: list[str] = []
        try:
            for status in ("prepared", "claimed"):
                for entity in restored.list("prepared_context", status=status):
                    if restored.claim(entity.id, "prepared_context", status, "expired",
                                      event_type="prepared_context_expired_on_restore"):
                        expirados.append(entity.id)
            for entity in restored.list("conversation", status="sending"):
                if restored.claim(entity.id, "conversation", "sending", "open",
                                  event_type="conversation_released_on_restore"):
                    liberadas.append(entity.id)
        finally:
            restored.close()
        return expirados, liberadas


__all__ = ["MemoryService", "ApprovalRequired", "WorkspaceInvalido", "load_config", "open_storage", "HUMAN_ONLY", "in_project"]
