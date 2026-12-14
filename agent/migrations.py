"""Migrações de schema versionadas.

A Fase 0 constatou que o schema evoluía apenas por `CREATE TABLE IF NOT EXISTS`,
sem versão e sem backfill. Uma tabela nova nascia vazia e ninguém era avisado —
foi assim que o histórico de versões anterior a 27/11/2026 se perdeu, de forma
irreversível.

Regras, conforme ARCHITECTURE.md §5:

1. `PRAGMA user_version` é a versão do schema. O estado auditado é a versão 1.
2. Migrações são numeradas, idempotentes e aplicadas em ordem, cada uma em sua
   transação, com `user_version` atualizado ao final.
3. Toda migração que acrescenta tabela declara `backfill`: ou uma função que
   repovoa, ou o motivo escrito de ser impossível. Declarar é obrigatório.
4. Migrações **nunca** apagam dados. Coluna obsoleta é abandonada, não removida.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable

BACKFILL_IMPOSSIBLE = "BACKFILL_IMPOSSIBLE"


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]
    #: função de repovoamento, ou BACKFILL_IMPOSSIBLE com o motivo logo abaixo.
    backfill: Callable[[sqlite3.Connection], None] | str
    backfill_note: str


def _noop(connection: sqlite3.Connection) -> None:
    return None


MIGRATIONS: list[Migration] = [
    Migration(
        version=1,
        name="declarar_schema_auditado",
        apply=_noop,
        backfill=_noop,
        backfill_note=(
            "Nenhum efeito. Apenas declara como versão 1 o schema que a Fase 0 auditou, "
            "para que daqui em diante toda mudança seja numerada. Bancos já existentes "
            "chegam aqui com user_version=0 e passam a 1 sem alteração de dados."
        ),
    ),
]


def current_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def pending(connection: sqlite3.Connection) -> list[Migration]:
    version = current_version(connection)
    return [m for m in MIGRATIONS if m.version > version]


def latest_version() -> int:
    return max((m.version for m in MIGRATIONS), default=0)


def migrate(connection: sqlite3.Connection) -> list[str]:
    """Aplica as migrações pendentes em ordem. Devolve os nomes aplicados.

    Cada migração roda em transação **explícita**. O `sqlite3` do Python abre
    transação implícita só antes de DML, nunca antes de DDL: com `with
    connection:` um `CREATE TABLE` sobrevivia ao rollback e deixava o schema
    meio-migrado. Na retentativa o DDL levantava `duplicate column name`, e como
    `Storage.__init__` chama `migrate`, **toda abertura do banco passava a falhar**.
    """
    atual = current_version(connection)
    if atual > latest_version():
        # Banco escrito por versão mais nova do código. Seguir em frente seria ler
        # e escrever um schema que este código não conhece.
        raise RuntimeError(
            f"Banco na versão de schema {atual}, mas este código conhece até {latest_version()}. "
            "Atualize o ContextForge ou restaure um backup compatível.")

    applied: list[str] = []
    isolamento_anterior = connection.isolation_level
    for migration in sorted(pending(connection), key=lambda m: m.version):
        if not callable(migration.backfill) and migration.backfill != BACKFILL_IMPOSSIBLE:
            raise ValueError(f"Migração {migration.version} não declarou backfill")
        connection.isolation_level = None  # controle manual: DDL dentro da transação
        try:
            connection.execute("BEGIN IMMEDIATE")
            migration.apply(connection)
            if callable(migration.backfill):
                migration.backfill(connection)
            # PRAGMA não aceita parâmetro vinculado; o valor é um int do próprio código.
            connection.execute(f"PRAGMA user_version={int(migration.version)}")
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.isolation_level = isolamento_anterior
        applied.append(migration.name)
    return applied
