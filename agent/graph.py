"""Builds the knowledge network (projects, memory, sources, agents, governance) from the live store."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .aop import project_registry
from .storage import Storage

HUBS = [
    ("hub:vault", "Vault Markdown", "Contratos AOP e notas em arquivos .md: abre no Obsidian ou em qualquer editor"),
    ("hub:core", "ContextForge Core", "SQLite (projeção) + event log JSONL append-only + versões"),
    ("hub:retrieval", "Recuperação híbrida", "FTS5/BM25 + embeddings locais + recência + confiabilidade"),
    ("hub:compiler", "Context Compiler", "Pacotes por tarefa e por papel com orçamento de tokens"),
    ("hub:mcp", "MCP Server", "Ponte padrão para Claude Code, OpenCode, Codex e outros"),
    ("hub:hitl", "Supervisão humana", "Fila de aprovações; só o humano aprova"),
    ("hub:import", "Importadores", "Staging + deduplicação + contradições + quarentena"),
    ("hub:global", "Memória global", "Preferências e conhecimento de longo prazo"),
]
HUB_EDGES = [("hub:vault", "hub:core", "sincroniza"), ("hub:core", "hub:retrieval", "indexa"), ("hub:retrieval", "hub:compiler", "alimenta"),
             ("hub:compiler", "hub:mcp", "entrega"), ("hub:mcp", "hub:hitl", "solicita"), ("hub:import", "hub:hitl", "revisão"),
             ("hub:hitl", "hub:core", "consolida"), ("hub:global", "hub:core", "")]
SOURCE_LABELS = {"claude_code_memory": "Claude Code · memórias", "claude_code_transcript": "Claude Code · sessões", "codex_session": "Codex (OpenAI) · sessões",
                 "chatgpt_transfer": "ChatGPT · transferência", "chatgpt_export": "ChatGPT · export", "claude_export": "Claude.ai · export", "contextforge_legacy": "ContextForge legado"}
KIND_GROUP = {"decision": "decision", "requirement": "requirement", "task": "task", "state": "state", "evidence": "evidence", "approval": "approval",
              "preference": "preference", "fact": "fact", "memory": "fact", "checkpoint": "state", "bug": "task"}


#: Janela em que um evento real do log marca o nó como atividade recente.
RECENT_WINDOW_HOURS = 24


def _recent_activity(storage: Storage, hours: int = RECENT_WINDOW_HOURS) -> set[str]:
    """Ids de entidades com evento no log dentro da janela. Só dado real; nada é inferido."""
    limite = datetime.now(timezone.utc) - timedelta(hours=hours)
    recentes: set[str] = set()
    for evento in storage.events():
        try:
            momento = datetime.fromisoformat(str(evento.get("timestamp", "")))
        except ValueError:
            continue
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=timezone.utc)
        if momento >= limite and evento.get("entity_id"):
            recentes.add(evento["entity_id"])
    return recentes


def build_graph(storage: Storage, max_entities_per_project: int = 60, include_staged: bool = True, anonymize: bool = False,
                project: str | None = None) -> dict[str, Any]:
    """Rede a partir do store vivo. ``project`` recorta a um projeto: nenhum nó de outro projeto entra."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    def node(node_id: str, label: str, group: str, detail: str = "", size: float = 1.0, **extra: Any) -> None:
        if node_id not in nodes:
            nodes[node_id] = {"id": node_id, "label": label, "group": group, "detail": detail, "size": size, **extra}

    def edge(source: str, target: str, label: str = "", weight: float = 1.0, dashed: bool = False) -> None:
        if source in nodes and target in nodes and source != target:
            edges.append({"source": source, "target": target, "label": label, "weight": weight, "dashed": dashed})

    for hub_id, label, detail in HUBS:
        node(hub_id, label, "hub", detail, 3.2)
    for source, target, label in HUB_EDGES:
        edge(source, target, label, 3)

    registry = project_registry(storage)
    if project is not None:
        registry = [item for item in registry if item["slug"] == project]
    aliases = {item["slug"]: (f"Projeto {chr(65 + index)}" if anonymize else item["title"].removeprefix("AOP — ")) for index, item in enumerate(registry)}
    for item in registry:
        pid = f"project:{item['slug']}"
        node(pid, aliases[item["slug"]], "project", item.get("repo") or "", 2.4, slug=item["slug"])
        edge(pid, "hub:vault", "contrato AOP", 2)
        edge(pid, "hub:core", "", 1)
    for item in registry:
        for other in (item.get("related") or []) + ([item["parent"]] if item.get("parent") else []):
            edge(f"project:{item['slug']}", f"project:{other}", "relacionado", 2, dashed=True)

    per_project: Counter = Counter()
    file_nodes: Counter = Counter()
    agents: Counter = Counter()
    todas = storage.list()
    # Fluxo ativo é só o que está de fato em envio agora: conversa travada em `sending`.
    active_flows = sum(1 for entity in todas if entity.kind == "conversation" and entity.status == "sending"
                       and (project is None or entity.metadata.get("aop_project") == project))
    recentes = _recent_activity(storage)
    entities = [entity for entity in todas if entity.status not in {"deleted"} and not (entity.kind == "task" and entity.origin == "aop")
                and (project is None or entity.metadata.get("aop_project") == project)]
    priority = {"decision": 0, "requirement": 1, "state": 2, "approval": 2, "evidence": 3, "task": 4, "preference": 5, "fact": 6}
    entities.sort(key=lambda entity: entity.updated_at, reverse=True)
    entities.sort(key=lambda entity: priority.get(KIND_GROUP.get(entity.kind, "fact"), 9))
    for entity in entities:
        project = entity.metadata.get("aop_project")
        owner = f"project:{project}" if project and f"project:{project}" in nodes else "hub:global"
        if per_project[owner] >= max_entities_per_project:
            continue
        per_project[owner] += 1
        group = KIND_GROUP.get(entity.kind, "fact")
        label = entity.kind.upper() if anonymize else entity.title[:70]
        node(entity.id, label, group, "" if anonymize else entity.body[:260], 1.0 if group != "decision" else 1.3,
             status=entity.status, reliability=entity.metadata.get("reliability", "nao-classificado"), origin=entity.origin.split(":")[0],
             recent=entity.id in recentes)
        edge(entity.id, owner, "", 1)
        source_file = entity.metadata.get("source_file")
        if source_file and entity.origin in {"obsidian", "aop"}:
            file_id = f"file:{source_file}"
            node(file_id, "nota" if anonymize else Path(source_file).name, "note", source_file if not anonymize else "", 1.2)
            if file_nodes[file_id] == 0:
                edge(file_id, "hub:vault", "", 1)
            file_nodes[file_id] += 1
            edge(entity.id, file_id, "", 0.6)
        if entity.origin.startswith("import:"):
            source_type = entity.origin.split(":", 1)[1]
            source_id = f"source:{source_type}"
            node(source_id, SOURCE_LABELS.get(source_type, source_type), "source", "Fonte histórica importada", 2.0)
            edge(source_id, "hub:import", "", 2)
            edge(entity.id, source_id, "importado", 0.6)
        if entity.origin.startswith("agent:"):
            agent = entity.origin.split(":", 1)[1]
            agent_id = f"agent:{agent}"
            node(agent_id, agent, "agent", f"Agente · papel {entity.metadata.get('role', '?')}", 2.2)
            edge(agent_id, "hub:mcp", "MCP/CLI", 2)
            edge(agent_id, entity.id, "registrou", 0.8)
            agents[agent] += 1
        if entity.kind == "approval":
            edge(entity.id, "hub:hitl", entity.status, 1.5)
        for relation in entity.relations:
            edge(entity.id, relation, "relação", 0.8)

    staged = Counter()
    if include_staged and project is None:
        try:
            rows = storage.connection.execute("SELECT source_type, COALESCE(project,'') project, status, COUNT(*) n FROM import_items GROUP BY 1,2,3").fetchall()
        except Exception:
            rows = []
        for row in rows:
            source_id = f"source:{row['source_type']}"
            node(source_id, SOURCE_LABELS.get(row["source_type"], row["source_type"]), "source", "Fonte histórica importada", 2.0)
            edge(source_id, "hub:import", "", 2)
            staged[(row["source_type"], row["project"], row["status"])] += row["n"]
        totals: Counter = Counter()
        for (source_type, project, status), count in staged.items():
            if status in {"staged", "conflict", "quarantined"}:
                totals[(source_type, project)] += count
        for (source_type, project), count in totals.items():
            target = f"project:{project}" if project and f"project:{project}" in nodes else "hub:global"
            edge(f"source:{source_type}", target, f"{count} em revisão", 0.5 + min(count, 200) / 60, dashed=True)

    groups = Counter(item["group"] for item in nodes.values())
    stats = {"nodes": len(nodes), "edges": len(edges), "projects": len(registry), "groups": dict(groups),
             "memories": sum(per_project.values()), "agents": len(agents),
             "active_flows": active_flows, "recent_window_hours": RECENT_WINDOW_HOURS,
             "recent": sum(1 for item in nodes.values() if item.get("recent")),
             "staged": sum(count for (_, _, status), count in staged.items() if status in {"staged", "conflict", "quarantined"}),
             "approved_imports": sum(count for (_, _, status), count in staged.items() if status == "approved")}
    return {"nodes": list(nodes.values()), "edges": edges, "stats": stats, "anonymized": anonymize, "project": project}


def render_html(graph: dict[str, Any], title: str = "ContextForge — rede de memória") -> str:
    template = (Path(__file__).with_name("graph_template.html")).read_text(encoding="utf-8")
    data = json.dumps(graph, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("__TITLE__", title).replace("/*__GRAPH_DATA__*/null", data)
