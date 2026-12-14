"""Backend PostgreSQL do Storage, com isolamento por organização via Row-Level Security.

Mesma API pública de `agent.storage.Storage` (save, get, claim, list, versions, fts,
append_event, events, reconstruct, integrity, metrics, next_id, cache/vector e reopen),
para que o painel e os serviços não saibam qual banco está por baixo.

Isolamento (duas barreiras):
1. a aplicação sempre filtra pela própria organização;
2. o banco recusa o resto: toda tabela tem `org_id`, RLS ligada com FORCE, e a política
   compara com `current_setting('nexus.org_id')`, definido por transação (`set_config(...,
   true)`), seguro com pool de conexões. A aplicação conecta como papel que NÃO é dono
   das tabelas e não tem BYPASSRLS; o schema é aplicado por outro papel (`apply_schema`).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .governance import Redactor
from .models import Entity, now_iso
from .storage import KIND_PREFIX, content_hash

try:  # dependência opcional: pip install -e '.[postgres]'
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - testado pela ausência explícita
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
_TABLES = ("counters", "entities", "entity_versions", "events", "metrics", "cache", "vectors")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS nexus_schema(version INTEGER NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS counters(
  org_id TEXT NOT NULL, kind TEXT NOT NULL, value BIGINT NOT NULL, PRIMARY KEY(org_id, kind));
CREATE TABLE IF NOT EXISTS entities(
  org_id TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  status TEXT NOT NULL, scope TEXT NOT NULL, origin TEXT NOT NULL,
  tags JSONB NOT NULL, relations JSONB NOT NULL, metadata JSONB NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  search TSVECTOR NOT NULL DEFAULT ''::tsvector,
  PRIMARY KEY(org_id, id));
CREATE INDEX IF NOT EXISTS entities_kind_status ON entities(org_id, kind, status);
CREATE INDEX IF NOT EXISTS entities_scope ON entities(org_id, scope);
CREATE INDEX IF NOT EXISTS entities_search ON entities USING GIN(search);
CREATE TABLE IF NOT EXISTS entity_versions(
  org_id TEXT NOT NULL, entity_id TEXT NOT NULL, version INTEGER NOT NULL, content_hash TEXT NOT NULL,
  snapshot JSONB NOT NULL, event_type TEXT NOT NULL, changed_at TEXT NOT NULL,
  PRIMARY KEY(org_id, entity_id, version));
CREATE TABLE IF NOT EXISTS events(
  org_id TEXT NOT NULL, seq BIGSERIAL, event JSONB NOT NULL, PRIMARY KEY(org_id, seq));
CREATE TABLE IF NOT EXISTS metrics(
  org_id TEXT NOT NULL, id BIGSERIAL, name TEXT NOT NULL, value DOUBLE PRECISION NOT NULL,
  metadata JSONB NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(org_id, id));
CREATE TABLE IF NOT EXISTS cache(
  org_id TEXT NOT NULL, key TEXT NOT NULL, result TEXT NOT NULL, dependencies TEXT NOT NULL,
  dependency_hashes TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(org_id, key));
CREATE TABLE IF NOT EXISTS vectors(
  org_id TEXT NOT NULL, entity_id TEXT NOT NULL, content_hash TEXT NOT NULL, vector TEXT NOT NULL,
  PRIMARY KEY(org_id, entity_id));
"""


def _rls_sql(app_role: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", app_role):
        raise ValueError("Nome de papel inválido.")
    parts = []
    for table in _TABLES:
        parts.append(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        parts.append(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        parts.append(f"DROP POLICY IF EXISTS tenant_isolation ON {table};")
        parts.append(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (org_id = current_setting('nexus.org_id', true)) "
            f"WITH CHECK (org_id = current_setting('nexus.org_id', true));")
        parts.append(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role};")
    parts.append(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {app_role};")
    parts.append(f"GRANT SELECT ON nexus_schema TO {app_role};")
    return "\n".join(parts)


def _require_driver() -> None:
    if psycopg is None:
        raise RuntimeError("PostgreSQL exige o pacote psycopg: pip install -e '.[postgres]'.")


def apply_schema(owner_dsn: str, *, app_role: str = "nexus_app") -> int:
    """Cria/atualiza o schema como DONO das tabelas e liga a RLS. Idempotente."""
    _require_driver()
    with psycopg.connect(owner_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(4242001)")
            cur.execute(SCHEMA_SQL)
            cur.execute(_rls_sql(app_role))
            cur.execute("SELECT COALESCE(MAX(version), 0) FROM nexus_schema")
            if cur.fetchone()[0] < SCHEMA_VERSION:
                cur.execute("INSERT INTO nexus_schema(version) VALUES (%s)", (SCHEMA_VERSION,))
        conn.commit()
    return SCHEMA_VERSION


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).lower()


_FTS_TOKEN = re.compile(r'"([^"]+)"(\*)?|(\S+)')


def fts_to_tsquery(query: str) -> str:
    """Converte a sintaxe FTS5 usada pelo projeto (`"palavra"* OR "x"`) em tsquery seguro."""
    terms: list[str] = []
    for quoted, star, bare in _FTS_TOKEN.findall(query or ""):
        raw = quoted or bare
        if raw.upper() in {"OR", "AND", "NOT"}:
            continue
        prefix = bool(star) or raw.endswith("*")
        for word in re.findall(r"[a-z0-9_]+", _normalize(raw)):
            terms.append(f"{word}:*" if prefix else word)
    return " | ".join(dict.fromkeys(terms))


class PostgresStorage:
    """Projeção de entidades + log de eventos append-only, ambos no PostgreSQL."""

    backend = "postgres"

    def __init__(self, dsn: str, org_id: str, *, data_dir: str | Path, redactor: Redactor | None = None):
        _require_driver()
        if not org_id or not isinstance(org_id, str):
            raise ValueError("PostgresStorage exige org_id (a organização dona dos dados).")
        self.dsn = dsn
        self.org_id = org_id
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # Armazenamentos locais que continuam em arquivo (aprendizado adaptativo, staging de
        # importação) usam este SQLite auxiliar; as entidades ficam no PostgreSQL.
        self.db_path = self.data_dir / "local-aux.db"
        self.event_path = self.data_dir / "events.pg"  # marcador: o log fica na tabela `events`
        self.redactor = redactor or Redactor()
        self.migrations_applied: list[int] = []
        self.pending_migrations: list[int] = []
        self._conn = psycopg.connect(dsn, autocommit=False, row_factory=dict_row)
        # `connection` é o SQLite auxiliar local (staging de importação, estatísticas de
        # importação). Não guarda entidades: essas estão só no PostgreSQL.
        self.connection = sqlite3.connect(self.db_path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=30000")
        with self._tx() as cur:
            cur.execute("SELECT COALESCE(MAX(version), 0) AS v FROM nexus_schema")
            if cur.fetchone()["v"] < SCHEMA_VERSION:
                raise RuntimeError("Schema PostgreSQL desatualizado: rode `python -m agent db-migrate`.")

    # ------------------------------------------------------------------ ciclo de vida
    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self) -> "PostgresStorage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def reopen(self) -> "PostgresStorage":
        return PostgresStorage(self.dsn, self.org_id, data_dir=self.data_dir, redactor=self.redactor)

    def health(self) -> str:
        try:
            with self._tx() as cur:
                cur.execute("SELECT 1")
            return "ok"
        except Exception:
            return "error"

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute("SELECT set_config('nexus.org_id', %s, true)", (self.org_id,))
                yield cur

    # ------------------------------------------------------------------ identidade
    def next_id(self, kind: str) -> str:
        if kind not in KIND_PREFIX:
            raise ValueError(f"Tipo de entidade desconhecido: {kind}")
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO counters(org_id, kind, value) VALUES (%s, %s, 1)
                   ON CONFLICT (org_id, kind) DO UPDATE SET value = counters.value + 1
                   RETURNING value""", (self.org_id, kind))
            value = cur.fetchone()["value"]
        return f"{KIND_PREFIX[kind]}-{value:03d}"

    # ------------------------------------------------------------------ escrita
    def _search_vector_sql(self) -> str:
        return ("setweight(to_tsvector('simple', %(s_title)s), 'A') || "
                "setweight(to_tsvector('simple', %(s_tags)s), 'B') || "
                "setweight(to_tsvector('simple', %(s_body)s), 'C')")

    def _params(self, entity: Entity) -> dict[str, Any]:
        return {
            "org_id": self.org_id, "id": entity.id, "kind": entity.kind, "title": entity.title,
            "body": entity.body, "status": entity.status, "scope": entity.scope, "origin": entity.origin,
            "tags": json.dumps(entity.tags, ensure_ascii=False, sort_keys=True),
            "relations": json.dumps(entity.relations, ensure_ascii=False, sort_keys=True),
            "metadata": json.dumps(entity.metadata, ensure_ascii=False, sort_keys=True),
            "created_at": entity.created_at, "updated_at": entity.updated_at,
            "s_title": _normalize(entity.title), "s_body": _normalize(entity.body),
            "s_tags": _normalize(" ".join(entity.tags)),
        }

    def _version(self, cur, entity: Entity, event_type: str) -> None:
        cur.execute("SELECT COALESCE(MAX(version), 0) + 1 AS v FROM entity_versions WHERE org_id=%s AND entity_id=%s",
                    (self.org_id, entity.id))
        version = cur.fetchone()["v"]
        cur.execute(
            """INSERT INTO entity_versions(org_id, entity_id, version, content_hash, snapshot, event_type, changed_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (self.org_id, entity.id, version, content_hash(entity),
             json.dumps(entity.to_dict(), ensure_ascii=False, sort_keys=True), event_type, entity.updated_at))

    def _event_row(self, event_type: str, entity_id: str | None, payload: dict[str, Any]) -> str:
        from .request_context import current_actor
        event = {"event": event_type, "entity_id": entity_id, "timestamp": now_iso(),
                 "payload": self.redactor.redact_value(payload)}
        actor = current_actor()
        if actor:
            event["actor"] = dict(actor)
        return json.dumps(event, ensure_ascii=False, sort_keys=True)

    def save(self, entity: Entity, event_type: str = "entity_saved") -> Entity:
        entity.title = self.redactor.redact(entity.title)
        entity.body = self.redactor.redact(entity.body)
        entity.metadata = self.redactor.redact_value(entity.metadata)
        entity.tags = [self.redactor.redact(tag) for tag in entity.tags]
        entity.updated_at = now_iso()
        params = self._params(entity)
        with self._tx() as cur:
            cur.execute(
                f"""INSERT INTO entities(org_id, id, kind, title, body, status, scope, origin, tags, relations,
                        metadata, created_at, updated_at, search)
                    VALUES (%(org_id)s, %(id)s, %(kind)s, %(title)s, %(body)s, %(status)s, %(scope)s, %(origin)s,
                        %(tags)s, %(relations)s, %(metadata)s, %(created_at)s, %(updated_at)s, {self._search_vector_sql()})
                    ON CONFLICT (org_id, id) DO UPDATE SET kind=EXCLUDED.kind, title=EXCLUDED.title,
                        body=EXCLUDED.body, status=EXCLUDED.status, scope=EXCLUDED.scope, origin=EXCLUDED.origin,
                        tags=EXCLUDED.tags, relations=EXCLUDED.relations, metadata=EXCLUDED.metadata,
                        created_at=EXCLUDED.created_at, updated_at=EXCLUDED.updated_at, search=EXCLUDED.search""",
                params)
            self._version(cur, entity, event_type)
            cur.execute("INSERT INTO events(org_id, event) VALUES (%s, %s)",
                        (self.org_id, self._event_row(event_type, entity.id, entity.to_dict())))
        return entity

    def claim(self, entity_id: str, kind: str, expected_status: str, claimed_status: str,
              event_type: str | None = None) -> Entity | None:
        event_type = event_type or f"{kind}_claimed"
        with self._tx() as cur:
            cur.execute(
                """UPDATE entities SET status=%s, updated_at=%s
                    WHERE org_id=%s AND id=%s AND kind=%s AND status=%s RETURNING *""",
                (claimed_status, now_iso(), self.org_id, entity_id, kind, expected_status))
            row = cur.fetchone()
            if row is None:
                return None
            entity = self._entity(row)
            self._version(cur, entity, event_type)
            cur.execute("INSERT INTO events(org_id, event) VALUES (%s, %s)",
                        (self.org_id, self._event_row(event_type, entity_id, entity.to_dict())))
        return entity

    def append_event(self, event_type: str, entity_id: str | None, payload: dict[str, Any]) -> None:
        with self._tx() as cur:
            cur.execute("INSERT INTO events(org_id, event) VALUES (%s, %s)",
                        (self.org_id, self._event_row(event_type, entity_id, payload)))

    def metric(self, name: str, value: float, metadata: dict[str, Any] | None = None) -> None:
        seguro = self.redactor.redact_value(metadata or {})
        with self._tx() as cur:
            cur.execute("INSERT INTO metrics(org_id, name, value, metadata, created_at) VALUES (%s,%s,%s,%s,%s)",
                        (self.org_id, name, value, json.dumps(seguro), now_iso()))

    # ------------------------------------------------------------------ leitura
    @staticmethod
    def _entity(row: dict[str, Any]) -> Entity:
        data = {key: row[key] for key in ("id", "kind", "title", "body", "status", "scope", "origin",
                                          "tags", "relations", "metadata", "created_at", "updated_at")}
        for key in ("tags", "relations", "metadata"):
            if isinstance(data[key], str):
                data[key] = json.loads(data[key])
        return Entity(**data)

    def get(self, entity_id: str) -> Entity | None:
        with self._tx() as cur:
            cur.execute("SELECT * FROM entities WHERE org_id=%s AND id=%s", (self.org_id, entity_id))
            row = cur.fetchone()
        return self._entity(row) if row else None

    def list(self, kind: str | None = None, status: str | None = None, scope: str | None = None,
             scope_prefix: str | None = None) -> list[Entity]:
        clauses, params = ["org_id=%s"], [self.org_id]
        if kind:
            clauses.append("kind=%s"); params.append(kind)
        if status:
            clauses.append("status=%s"); params.append(status)
        if scope:
            clauses.append("scope=%s"); params.append(scope)
        if scope_prefix:
            clauses.append("(scope=%s OR scope LIKE %s)")
            params.extend([scope_prefix, scope_prefix.replace("%", r"\%").replace("_", r"\_") + "/%"])
        with self._tx() as cur:
            cur.execute("SELECT * FROM entities WHERE " + " AND ".join(clauses) + " ORDER BY updated_at DESC", params)
            rows = cur.fetchall()
        return [self._entity(row) for row in rows]

    def versions(self, entity_id: str) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute("""SELECT entity_id, version, content_hash, snapshot, event_type, changed_at
                             FROM entity_versions WHERE org_id=%s AND entity_id=%s ORDER BY version""",
                        (self.org_id, entity_id))
            rows = cur.fetchall()
        return [dict(row) for row in rows]

    def fts(self, query: str, limit: int = 200) -> list[tuple[str, float]]:
        tsquery = fts_to_tsquery(query)
        if not tsquery:
            return []
        with self._tx() as cur:
            cur.execute(
                """SELECT id, ts_rank('{0.1, 0.4, 0.8, 1.0}', search, q) AS rank
                     FROM entities, to_tsquery('simple', %s) q
                    WHERE org_id=%s AND search @@ q ORDER BY rank DESC LIMIT %s""",
                (tsquery, self.org_id, limit))
            rows = cur.fetchall()
        return [(row["id"], float(row["rank"])) for row in rows]

    def events(self) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute("SELECT event FROM events WHERE org_id=%s ORDER BY seq", (self.org_id,))
            return [row["event"] for row in cur.fetchall()]

    def reconstruct(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for event in self.events():
            if event.get("entity_id") and isinstance(event.get("payload"), dict) and "kind" in event["payload"]:
                state[event["entity_id"]] = event["payload"]
        return state

    def metrics(self) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute("SELECT id, name, value, metadata, created_at FROM metrics WHERE org_id=%s ORDER BY id",
                        (self.org_id,))
            return [dict(row) for row in cur.fetchall()]

    def integrity(self) -> dict[str, Any]:
        with self._tx() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM entities WHERE org_id=%s", (self.org_id,))
            entities = cur.fetchone()["n"]
            cur.execute("""SELECT COUNT(DISTINCT entity_id) AS n FROM entity_versions v WHERE org_id=%s
                             AND NOT EXISTS (SELECT 1 FROM entities e WHERE e.org_id=v.org_id AND e.id=v.entity_id)""",
                        (self.org_id,))
            orphans = cur.fetchone()["n"]
        reconstructed = len(self.reconstruct())
        problems = []
        if reconstructed < entities:
            problems.append(f"event log não cobre todas as entidades ({reconstructed}/{entities})")
        if orphans:
            problems.append(f"{orphans} entidade(s) com histórico de versões mas ausentes de entities")
        return {"ok": not problems, "sqlite": "n/a (postgres)", "entities": entities, "fts_indexed": entities,
                "event_log_entities": reconstructed, "orphan_versions": orphans, "problems": problems}

    # ------------------------------------------------------------------ cache e vetores
    def cache_get(self, key: str) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute("SELECT key, result, dependencies, dependency_hashes, created_at FROM cache WHERE org_id=%s AND key=%s",
                        (self.org_id, key))
            row = cur.fetchone()
        return dict(row) if row else None

    def cache_put(self, key: str, result: str, dependencies: str, dependency_hashes: str) -> None:
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO cache(org_id, key, result, dependencies, dependency_hashes, created_at)
                   VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (org_id, key) DO UPDATE SET result=EXCLUDED.result,
                   dependencies=EXCLUDED.dependencies, dependency_hashes=EXCLUDED.dependency_hashes,
                   created_at=EXCLUDED.created_at""",
                (self.org_id, key, result, dependencies, dependency_hashes, now_iso()))

    def vector_get(self, entity_id: str) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute("SELECT content_hash, vector FROM vectors WHERE org_id=%s AND entity_id=%s",
                        (self.org_id, entity_id))
            row = cur.fetchone()
        return dict(row) if row else None

    def vector_put(self, entity_id: str, digest: str, vector: str) -> None:
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO vectors(org_id, entity_id, content_hash, vector) VALUES (%s,%s,%s,%s)
                   ON CONFLICT (org_id, entity_id) DO UPDATE SET content_hash=EXCLUDED.content_hash,
                   vector=EXCLUDED.vector""", (self.org_id, entity_id, digest, vector))


def table_digest(rows: list[dict[str, Any]]) -> str:
    """Hash canônico de um conjunto de linhas, independente da ordem e do backend."""
    canonical = sorted(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) for row in rows)
    return hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest()


__all__ = ["PostgresStorage", "apply_schema", "fts_to_tsquery", "table_digest"]
