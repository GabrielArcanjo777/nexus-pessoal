"""Diagnóstico de identidade e saúde de um workspace, somente leitura.

Responde, antes de qualquer servidor ou migração, às perguntas que custaram uma
tarde em 29/11/2026: qual banco é este, ele bate com qual vault, há outro
servidor na porta, há migração pendente, há envio interrompido?

Regras:

* **Não escreve nada.** O banco é aberto com ``mode=ro``; se ele não existir,
  nada é criado. Não usa `Storage`, porque `Storage` cria e prepara o banco.
* **Não lê ambiente nem credencial.** O vault só entra se for informado.
* **Não decide.** Devolve bloqueios e avisos com a ação sugerida; quem escolhe o
  workspace canônico é o humano.
"""
from __future__ import annotations

import json
import re
import socket
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .migrations import MIGRATIONS, latest_version
from .storage import SCHEMA

#: Tabelas criadas sob demanda por módulos conhecidos, fora do `SCHEMA` base.
TABELAS_SOB_DEMANDA = {
    "nexus_learning_records": "histórico do Adaptive Learning (criada na primeira escrita)",
}


def _tabelas_base() -> set[str]:
    nomes = set(re.findall(r"CREATE (?:VIRTUAL )?TABLE IF NOT EXISTS (\w+)", SCHEMA))
    fts = {f"{n}_{s}" for n in nomes for s in ("data", "idx", "content", "docsize", "config")}
    return nomes | fts | {"sqlite_sequence", "sqlite_stat1"}


def _normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFC", texto or "")
    texto = re.sub(r"^\s*[-*]\s+(\[[ xX]\]\s+)?", "", texto, flags=re.M)
    return re.sub(r"\s+", " ", texto).strip().lower()


def _dentro_de_checkout(pasta: Path) -> Path | None:
    for candidato in (pasta, *pasta.parents):
        if (candidato / ".git").exists():
            return candidato
    return None


def _abrir_somente_leitura(banco: Path) -> sqlite3.Connection:
    """Abre sem criar arquivo algum.

    `mode=ro` num banco em WAL ainda cria o `-shm` ao lado. Sem `-wal` presente
    não há conteúdo pendente fora do arquivo principal, e `immutable=1` lê sem
    tocar no diretório. Com `-wal` presente (outro processo ativo ou fechamento
    sujo), o conteúdo dele importa: aí vale `mode=ro`, e o `-shm` já existe.
    """
    if Path(f"{banco}-wal").exists():
        return sqlite3.connect(f"file:{banco.as_posix()}?mode=ro", uri=True, timeout=5)
    return sqlite3.connect(f"file:{banco.as_posix()}?immutable=1", uri=True, timeout=5)


def _porta_em_uso(porta: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", porta)) == 0


def _ler_eventos(caminho: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(caminho), "exists": caminho.exists(), "lines": 0,
                            "unreadable_lines": 0, "last_timestamp": None, "entity_ids": set()}
    if not caminho.exists():
        return info
    with caminho.open(encoding="utf-8", errors="replace") as fluxo:
        for linha in fluxo:
            if not linha.strip():
                continue
            info["lines"] += 1
            try:
                evento = json.loads(linha)
            except json.JSONDecodeError:
                info["unreadable_lines"] += 1
                continue
            info["last_timestamp"] = evento.get("timestamp") or info["last_timestamp"]
            if evento.get("entity_id"):
                info["entity_ids"].add(evento["entity_id"])
    return info


def diagnose(workspace: str | Path, *, vault: str | Path | None = None, port: int | None = None,
             workspace_source: str = "explicito") -> dict[str, Any]:
    """Laudo do workspace. ``workspace_source`` é ``explicito`` ou ``diretorio_atual``."""
    raiz = Path(workspace).resolve()
    dados = raiz / ".ai-agent"
    banco = dados / "agent.db"
    bloqueios: list[str] = []
    avisos: list[str] = []

    checkout = _dentro_de_checkout(raiz)
    laudo: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "workspace": {"path": str(raiz), "source": workspace_source,
                      "inside_git_checkout": checkout is not None,
                      "git_checkout": str(checkout) if checkout else None},
    }
    if workspace_source == "diretorio_atual":
        avisos.append("workspace resolvido pelo diretório atual; informe --workspace para não abrir outro banco por engano")
    if checkout is not None:
        avisos.append(f"os dados ficam dentro de um checkout de código ({checkout}); prefira um diretório de dados separado")

    db: dict[str, Any] = {"path": str(banco), "exists": banco.exists()}
    entidades: list[tuple[str, str, str, str, str, str]] = []
    if not banco.exists():
        bloqueios.append(f"banco inexistente em {banco}; nada foi criado. Confira o --workspace")
    else:
        try:
            con = _abrir_somente_leitura(banco)
            try:
                versao = int(con.execute("PRAGMA user_version").fetchone()[0])
                db["quick_check"] = con.execute("PRAGMA quick_check").fetchone()[0]
                tabelas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "entities" in tabelas:
                    entidades = con.execute(
                        "SELECT id, kind, status, body, metadata, updated_at FROM entities").fetchall()
            finally:
                con.close()
        except sqlite3.Error as erro:
            bloqueios.append(f"não foi possível ler o banco em modo somente leitura: {erro}")
            versao, tabelas = None, set()
            db["quick_check"] = None
        db["schema_version"] = versao
        db["latest_known_version"] = latest_version()
        db["pending_migrations"] = [m.version for m in MIGRATIONS if versao is not None and m.version > versao]
        extras = sorted(tabelas - _tabelas_base())
        db["extra_tables"] = {nome: TABELAS_SOB_DEMANDA.get(nome, "desconhecida") for nome in extras}
        db["entities"] = len(entidades)
        db["by_kind"] = _contar(e[1] for e in entidades)
        db["by_status"] = _contar(e[2] for e in entidades)
        db["last_entity_update"] = max((e[5] for e in entidades), default=None)
        db["stuck_conversations"] = sorted(e[0] for e in entidades if e[1] == "conversation" and e[2] == "sending")
        db["open_prepared_contexts"] = sorted(e[0] for e in entidades if e[1] == "prepared_context" and e[2] == "prepared")
        if db.get("quick_check") not in (None, "ok"):
            bloqueios.append(f"integridade do SQLite: {db['quick_check']}")
        if versao is not None and versao > latest_version():
            bloqueios.append(f"schema {versao} mais novo que este código ({latest_version()}); não abra com esta versão")
        if db["pending_migrations"] and entidades:
            avisos.append("migração pendente com dados: rode `python -m agent migrate` (faz backup antes)")
        desconhecidas = [n for n, d in db["extra_tables"].items() if d == "desconhecida"]
        if desconhecidas:
            avisos.append("tabelas fora do esquema conhecido: " + ", ".join(desconhecidas))
        if db["stuck_conversations"]:
            avisos.append("conversa(s) travada(s) em envio: " + ", ".join(db["stuck_conversations"])
                          + ". Confira o provedor e libere com `python -m agent release-conversation`")
    laudo["database"] = db

    eventos = _ler_eventos(dados / "events.jsonl")
    ids_banco = {e[0] for e in entidades}
    faltando = sorted(ids_banco - eventos["entity_ids"])
    laudo["events"] = {k: v for k, v in eventos.items() if k != "entity_ids"}
    laudo["events"]["entities_in_log"] = len(eventos["entity_ids"])
    laudo["events"]["db_ids_missing_from_log"] = faltando
    if entidades and not eventos["exists"]:
        bloqueios.append("banco com dados e sem events.jsonl: a reconstrução pelo log é impossível")
    elif faltando:
        avisos.append(f"{len(faltando)} entidade(s) do banco sem nenhum evento no log")
    if eventos["unreadable_lines"]:
        avisos.append(f"{eventos['unreadable_lines']} linha(s) ilegível(is) no events.jsonl")

    laudo["vault"] = _conferir_vault(Path(vault).resolve() if vault else None, entidades, avisos)
    if port is not None:
        em_uso = _porta_em_uso(port)
        laudo["port"] = {"port": port, "in_use": em_uso}
        if em_uso:
            avisos.append(f"a porta {port} já tem um servidor ativo; não inicie outro sem identificar o atual")
    laudo["blockers"] = bloqueios
    laudo["warnings"] = avisos
    laudo["verdict"] = "bloqueado" if bloqueios else ("atencao" if avisos else "ok")
    return laudo


def _contar(valores) -> dict[str, int]:
    contagem: dict[str, int] = {}
    for valor in valores:
        contagem[valor] = contagem.get(valor, 0) + 1
    return dict(sorted(contagem.items()))


def _conferir_vault(vault: Path | None, entidades, avisos: list[str]) -> dict[str, Any]:
    """Confere cada entidade com `source_file` contra o arquivo do vault, sem escrever."""
    info: dict[str, Any] = {"path": str(vault) if vault else None, "given": vault is not None}
    if vault is None:
        avisos.append("vault não informado: a correspondência banco ↔ vault não foi conferida")
        return info
    info["exists"] = vault.is_dir()
    if not info["exists"]:
        avisos.append(f"vault inexistente: {vault}")
        return info
    projetos = vault / "02 - Projetos"
    info["projects"] = sorted(p.name for p in projetos.iterdir() if p.is_dir()) if projetos.is_dir() else []
    verificadas = ausentes = confere = diverge = geradas = 0
    cache: dict[Path, str] = {}
    exemplos: list[str] = []
    for entidade_id, _kind, _status, corpo, meta_json, _ in entidades:
        if _kind == "project":
            continue  # registro central derivado; não é trecho do Markdown AOP
        try:
            meta = json.loads(meta_json or "{}")
        except json.JSONDecodeError:
            continue
        origem = meta.get("source_file")
        if not isinstance(origem, str) or not origem:
            continue
        verificadas += 1
        arquivo = vault / origem
        if not arquivo.is_file():
            ausentes += 1
            if len(exemplos) < 5:
                exemplos.append(f"{entidade_id}: {origem}")
            continue
        if str(meta.get("vault_source_id", "")).startswith("project::"):
            geradas += 1  # tarefa criada pela sincronização, corpo fixo (aop.py)
            continue
        texto = cache.setdefault(arquivo, _normalizar(arquivo.read_text(encoding="utf-8", errors="replace")))
        trecho = _normalizar(corpo)[:120]
        if trecho and trecho in texto:
            confere += 1
        elif "redacted" in trecho or "***" in trecho:
            confere += 1  # mascarado pelo Redactor; o resto do registro conferiu a origem
        else:
            diverge += 1
    info.update({"sources_checked": verificadas, "sources_missing": ausentes, "content_match": confere,
                 "content_diverge": diverge, "generated_by_sync": geradas, "missing_examples": exemplos})
    if ausentes:
        avisos.append(f"{ausentes} de {verificadas} fonte(s) do banco não existem neste vault; ele pode não ser o vault deste workspace")
    if diverge:
        avisos.append(f"{diverge} registro(s) com conteúdo diferente do arquivo de origem no vault; sincronize só depois de revisar")
    return info


__all__ = ["diagnose", "TABELAS_SOB_DEMANDA"]
