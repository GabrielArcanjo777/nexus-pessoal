from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .governance import Redactor
from .migrations import migrate, pending as pending_migrations
from .models import Entity, now_iso


class MigracaoPendente(RuntimeError):
    """O banco tem dados e migrações pendentes, e quem abriu não pode migrar.

    Migrar dados reais exige backup verificado e decisão humana: o caminho é
    `python -m agent migrate --workspace <pasta>`, que faz as duas coisas.
    """

    def __init__(self, db_path: Path, versao_atual: int, pendentes: list[int]):
        self.db_path = Path(db_path)
        self.versao_atual = versao_atual
        self.pendentes = list(pendentes)
        super().__init__(
            f"O banco {self.db_path} está na versão de schema {versao_atual} e tem dados; "
            f"migração(ões) pendente(s): {', '.join(map(str, self.pendentes))}. Nada foi alterado. "
            "Rode `python -m agent migrate --workspace <pasta>`: ele faz um backup verificado antes de migrar.")


KIND_PREFIX = {
    "project": "PROJ", "task": "TASK", "decision": "DEC", "bug": "BUG", "fact": "FACT", "file": "FILE", "checkpoint": "CHK",
    "requirement": "REQ", "preference": "PREF", "evidence": "EVD", "state": "STATE", "approval": "APR",
    "memory": "MEM", "event": "EVT",
    # Fase 3: contratos de sessão e mensagem do LLM Gateway.
    "session": "SESS", "message": "MSG",
    # Fase 4: avaliação humana do MVP.
    "evaluation": "EVAL",
    # Fase 5A.2: contratos de conversa do Provider Gateway (secao 3.3).
    "conversation": "CONV", "turn": "TURN", "execution": "EXEC", "prepared_context": "PREP",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS counters(kind TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS entities(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 status TEXT NOT NULL, scope TEXT NOT NULL, origin TEXT NOT NULL,
 tags TEXT NOT NULL, relations TEXT NOT NULL, metadata TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entities_kind_status ON entities(kind, status);
CREATE INDEX IF NOT EXISTS idx_entities_scope ON entities(scope);
CREATE TABLE IF NOT EXISTS cache(
 key TEXT PRIMARY KEY, result TEXT NOT NULL, dependencies TEXT NOT NULL,
 dependency_hashes TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metrics(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, value REAL NOT NULL,
 metadata TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entity_versions(
 entity_id TEXT NOT NULL, version INTEGER NOT NULL, content_hash TEXT NOT NULL,
 snapshot TEXT NOT NULL, event_type TEXT NOT NULL, changed_at TEXT NOT NULL,
 PRIMARY KEY(entity_id, version)
);
CREATE TABLE IF NOT EXISTS vectors(
 entity_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, vector TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
 id UNINDEXED, scope UNINDEXED, kind UNINDEXED, title, body, tags,
 tokenize='unicode61 remove_diacritics 2'
);
"""


def content_hash(entity: Entity) -> str:
    payload = json.dumps([entity.kind, entity.title, entity.body, entity.status, entity.scope, entity.tags, entity.relations, entity.metadata], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Storage:
    """SQLite projection + append-only JSONL event log.

    O backend PostgreSQL (`agent.pg_storage.PostgresStorage`) expõe a mesma API pública;
    use `open_storage` para escolher pelo ambiente.

    Every write goes through `save`, which masks secrets, records a version snapshot,
    refreshes the full-text index and appends an event. The event log is the history;
    the tables are a rebuildable read model.
    """

    def __init__(self, db_path: str | Path, event_path: str | Path, redactor: Redactor | None = None,
                 apply_migrations: bool = True, defer_migrations: bool = False):
        """Abre (ou cria) o banco.

        Banco novo ou sem entidades é migrado sempre: não há dado a proteger.
        Banco **com dados** e migração pendente: ``apply_migrations=True`` migra
        (comportamento histórico, usado em testes e workspaces descartáveis);
        ``False`` levanta `MigracaoPendente` sem tocar em nada, a menos que
        ``defer_migrations=True``, que abre sem migrar (uso do comando `migrate`,
        que faz backup antes).
        """
        self.db_path = Path(db_path)
        self.event_path = Path(event_path)
        self.redactor = redactor or Redactor()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.event_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.db_path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=30000")
        # A checagem vem antes de qualquer escrita: até `journal_mode=WAL`
        # converte o arquivo de um banco legado.
        faltam = [m.version for m in pending_migrations(self.connection)]
        tem_dados = False
        if faltam:
            existe = self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities'").fetchone()
            tem_dados = bool(existe) and self.connection.execute(
                "SELECT EXISTS(SELECT 1 FROM entities)").fetchone()[0] == 1
        if faltam and tem_dados and not apply_migrations:
            versao = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            self.connection.close()
            self.connection = None
            if defer_migrations:
                # Reabre sem migrar e sem o reindex de abertura: o comando `migrate`
                # faz o backup sobre o banco exatamente como está.
                self.connection = sqlite3.connect(self.db_path, timeout=30)
                self.connection.row_factory = sqlite3.Row
                self.connection.execute("PRAGMA busy_timeout=30000")
                self.migrations_applied = []
                self.pending_migrations = faltam
                return
            raise MigracaoPendente(self.db_path, versao, faltam)
        # WAL + NORMAL keeps durability on commit boundaries and is much faster on spinning disks.
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.executescript(SCHEMA)
        self.migrations_applied = migrate(self.connection)
        self.pending_migrations = []
        self._backfill_index()

    backend = "sqlite"

    @property
    def data_dir(self) -> Path:
        """Pasta de dados da instância (auth, credenciais, caixa de saída, auxiliares)."""
        return self.db_path.resolve().parent

    def reopen(self) -> "Storage":
        """Nova conexão ao mesmo banco: usada por requisição no painel multithread."""
        return Storage(self.db_path, self.event_path, self.redactor)

    def health(self) -> str:
        try:
            conexao = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=2)
            try:
                conexao.execute("SELECT 1").fetchone()
            finally:
                conexao.close()
            return "ok"
        except sqlite3.Error:
            return "error"

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ identity
    def next_id(self, kind: str) -> str:
        if kind not in KIND_PREFIX:
            raise ValueError(f"Tipo de entidade desconhecido: {kind}")
        prefix = KIND_PREFIX[kind]
        with self.connection:
            # Um comando só: ler e somar em dois passos dava o mesmo número a dois pedidos simultâneos,
            # e o segundo registro apagava o primeiro.
            value = self.connection.execute(
                "INSERT INTO counters(kind,value) VALUES(?,1) ON CONFLICT(kind) DO UPDATE SET value=value+1 RETURNING value",
                (kind,)).fetchone()["value"]
        return f"{prefix}-{value:03d}"

    # ------------------------------------------------------------------ writes
    def save(self, entity: Entity, event_type: str = "entity_saved") -> Entity:
        entity.title = self.redactor.redact(entity.title)
        entity.body = self.redactor.redact(entity.body)
        entity.metadata = self.redactor.redact_value(entity.metadata)
        entity.tags = [self.redactor.redact(tag) for tag in entity.tags]
        entity.updated_at = now_iso()
        values = self._row_values(entity)
        columns = list(values)
        digest = content_hash(entity)
        sql = f"INSERT INTO entities({','.join(columns)}) VALUES({','.join('?' for _ in columns)}) ON CONFLICT(id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in columns if c != "id")
        with self.connection:
            self.connection.execute(sql, tuple(values[c] for c in columns))
            version = (self.connection.execute("SELECT COALESCE(MAX(version),0) FROM entity_versions WHERE entity_id=?", (entity.id,)).fetchone()[0]) + 1
            self.connection.execute("INSERT INTO entity_versions(entity_id,version,content_hash,snapshot,event_type,changed_at) VALUES(?,?,?,?,?,?)", (entity.id, version, digest, json.dumps(entity.to_dict(), ensure_ascii=False, sort_keys=True), event_type, entity.updated_at))
            self._index(entity)
        self.append_event(event_type, entity.id, entity.to_dict())
        return entity

    def _index(self, entity: Entity) -> None:
        self.connection.execute("DELETE FROM entities_fts WHERE id=?", (entity.id,))
        self.connection.execute("INSERT INTO entities_fts(id,scope,kind,title,body,tags) VALUES(?,?,?,?,?,?)", (entity.id, entity.scope, entity.kind, entity.title, entity.body, " ".join(entity.tags)))

    def _backfill_index(self) -> None:
        indexed = self.connection.execute("SELECT COUNT(*) FROM entities_fts").fetchone()[0]
        total = self.connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        if indexed != total:
            self.reindex()

    def reindex(self) -> int:
        with self.connection:
            self.connection.execute("DELETE FROM entities_fts")
            entities = [self._entity(row) for row in self.connection.execute("SELECT * FROM entities").fetchall()]
            for entity in entities:
                self._index(entity)
        return len(entities)

    # ------------------------------------------------------------------ reads
    def get(self, entity_id: str) -> Entity | None:
        row = self.connection.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        return self._entity(row) if row else None

    def claim(self, entity_id: str, kind: str, expected_status: str, claimed_status: str,
              event_type: str | None = None) -> Entity | None:
        """Troca de status condicional e atômica (compare-and-set), com versão e evento.

        Devolve ``None`` quando o status atual não é ``expected_status``: outro
        processo chegou antes. ``event_type`` nomeia a transição no histórico;
        o padrão continua ``<kind>_claimed``.
        """
        event_type = event_type or f"{kind}_claimed"
        entity = None
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE entities SET status=?, updated_at=? WHERE id=? AND kind=? AND status=?",
                (claimed_status, now_iso(), entity_id, kind, expected_status),
            )
            if cursor.rowcount != 1:
                return None
            row = self.connection.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
            entity = self._entity(row)
            version = self.connection.execute(
                "SELECT COALESCE(MAX(version),0) FROM entity_versions WHERE entity_id=?",
                (entity_id,),
            ).fetchone()[0] + 1
            self.connection.execute(
                "INSERT INTO entity_versions(entity_id,version,content_hash,snapshot,event_type,changed_at) VALUES(?,?,?,?,?,?)",
                (entity_id, version, content_hash(entity),
                 json.dumps(entity.to_dict(), ensure_ascii=False, sort_keys=True),
                 event_type, entity.updated_at),
            )
            self._index(entity)
        self.append_event(event_type, entity_id, entity.to_dict())
        return entity

    def list(self, kind: str | None = None, status: str | None = None, scope: str | None = None, scope_prefix: str | None = None) -> list[Entity]:
        clauses, params = [], []
        if kind:
            clauses.append("kind=?"); params.append(kind)
        if status:
            clauses.append("status=?"); params.append(status)
        if scope:
            clauses.append("scope=?"); params.append(scope)
        if scope_prefix:
            clauses.append("(scope=? OR scope LIKE ?)"); params.extend([scope_prefix, scope_prefix + "/%"])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.connection.execute("SELECT * FROM entities" + where + " ORDER BY updated_at DESC", params).fetchall()
        return [self._entity(row) for row in rows]

    def versions(self, entity_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT * FROM entity_versions WHERE entity_id=? ORDER BY version", (entity_id,)).fetchall()
        return [{**dict(row), "snapshot": json.loads(row["snapshot"])} for row in rows]

    def fts(self, query: str, limit: int = 200) -> list[tuple[str, float]]:
        if not query.strip():
            return []
        try:
            rows = self.connection.execute("SELECT id, bm25(entities_fts, 0, 0, 0, 4.0, 1.0, 2.0) AS rank FROM entities_fts WHERE entities_fts MATCH ? ORDER BY rank LIMIT ?", (query, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [(row["id"], -float(row["rank"])) for row in rows]

    # ------------------------------------------------------------------ events
    def append_event(self, event_type: str, entity_id: str | None, payload: dict[str, Any]) -> None:
        event = {"event": event_type, "entity_id": entity_id, "timestamp": now_iso(), "payload": self.redactor.redact_value(payload)}
        from .request_context import current_actor
        actor = current_actor()
        if actor:
            event["actor"] = dict(actor)
        linha = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
        # Se uma escrita anterior foi cortada no meio (queda do processo), a última
        # linha não termina em "\n" e o próximo evento seria colado nela, ficando
        # ilegível também. O fragmento fica isolado na própria linha (e `events()`
        # o ignora); o evento novo começa numa linha limpa.
        if self.event_path.exists() and self.event_path.stat().st_size:
            with self.event_path.open("rb") as fim:
                fim.seek(-1, 2)
                if fim.read(1) != b"\n":
                    linha = "\n" + linha
        with self.event_path.open("a", encoding="utf-8") as stream:
            stream.write(linha)

    def events(self) -> list[dict[str, Any]]:
        if not self.event_path.exists():
            return []
        events = []
        for line in self.event_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                # A torn final line (crash mid-write) must not make the whole history unreadable.
                continue
        return events

    def reconstruct(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for event in self.events():
            if event.get("entity_id") and isinstance(event.get("payload"), dict) and "kind" in event["payload"]:
                state[event["entity_id"]] = event["payload"]
        return state

    def _highest_seen(self, prefix: str) -> int:
        """Maior número já emitido para um prefixo, somando todas as fontes.

        O log pode ter sido rotacionado ou truncado; `entity_versions` não é
        apagado pelo rebuild; e o contador atual é a terceira testemunha. IDs já
        gravados no vault como marcador `cf:` não podem ser reemitidos.
        """
        highest = 0
        for table in ("entities", "entity_versions"):
            column = "id" if table == "entities" else "entity_id"
            rows = self.connection.execute(f"SELECT DISTINCT {column} AS value FROM {table}").fetchall()
            for row in rows:
                head, _, tail = str(row["value"]).partition("-")
                if head == prefix and tail.isdigit():
                    highest = max(highest, int(tail))
        return highest

    def rebuild_database(self, force: bool = False) -> int:
        state = self.reconstruct()
        atuais = self.connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        if len(state) < atuais and not force:
            # O rebuild apagava tudo em silêncio quando o log estava truncado, e
            # `integrity()` ainda atestava saúde. Reconstruir para menos é perda de
            # dados, não recuperação: exige decisão explícita de quem opera.
            raise ValueError(
                f"O event log reconstrói {len(state)} entidades, mas o banco tem {atuais}. "
                "Reconstruir apagaria as demais. Faça backup e use force=True se for mesmo isso que quer.")
        # Lido antes do DELETE: o contador vigente é uma das testemunhas de R16.
        previous = {row["kind"]: int(row["value"]) for row in self.connection.execute("SELECT kind,value FROM counters").fetchall()}
        seen = {kind: self._highest_seen(prefix) for kind, prefix in KIND_PREFIX.items()}
        with self.connection:
            self.connection.execute("DELETE FROM entities")
            self.connection.execute("DELETE FROM counters")
            for data in state.values():
                entity = Entity(**data)
                values = self._row_values(entity)
                columns = list(values)
                self.connection.execute(f"INSERT INTO entities({','.join(columns)}) VALUES({','.join('?' for _ in columns)})", tuple(values[c] for c in columns))
            for kind, prefix in KIND_PREFIX.items():
                numbers = []
                for entity_id in state:
                    head, _, tail = entity_id.partition("-")
                    if head == prefix and tail.isdigit():
                        numbers.append(int(tail))
                # Contador nunca regride: um ID já emitido jamais é reemitido (R16).
                self.connection.execute("INSERT INTO counters(kind,value) VALUES(?,?)",
                                        (kind, max([*numbers, previous.get(kind, 0), seen.get(kind, 0)], default=0)))
        self.reindex()
        return len(state)

    # ------------------------------------------------------------------ health
    def integrity(self) -> dict[str, Any]:
        check = self.connection.execute("PRAGMA integrity_check").fetchone()[0]
        entities = self.connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        indexed = self.connection.execute("SELECT COUNT(*) FROM entities_fts").fetchone()[0]
        reconstructed = len(self.reconstruct())
        orphan_versions = self.connection.execute("SELECT COUNT(DISTINCT entity_id) FROM entity_versions WHERE entity_id NOT IN (SELECT id FROM entities)").fetchone()[0]
        problems = []
        if check != "ok":
            problems.append(f"sqlite integrity_check: {check}")
        if indexed != entities:
            problems.append(f"índice FTS desatualizado ({indexed}/{entities})")
        if reconstructed < entities:
            problems.append(f"event log não cobre todas as entidades ({reconstructed}/{entities})")
        if orphan_versions:
            # Este numero era calculado e jogado fora. Era o unico sinal capaz de
            # denunciar entidades apagadas por um rebuild sobre log truncado.
            problems.append(f"{orphan_versions} entidade(s) com histórico de versões mas ausentes de entities")
        return {"ok": not problems, "sqlite": check, "entities": entities, "fts_indexed": indexed, "event_log_entities": reconstructed, "orphan_versions": orphan_versions, "problems": problems}

    # ------------------------------------------------------------------ metrics
    def metrics(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT * FROM metrics ORDER BY id").fetchall()
        return [{**dict(row), "metadata": json.loads(row["metadata"])} for row in rows]

    def metric(self, name: str, value: float, metadata: dict[str, Any] | None = None) -> None:
        with self.connection:
            # metric() era o quarto caminho de escrita e o unico sem redacao:
            # compiler._pack chama a cada compile, com metadata vinda do chamador.
            seguro = self.redactor.redact_value(metadata or {})
            self.connection.execute("INSERT INTO metrics(name,value,metadata,created_at) VALUES(?,?,?,?)", (name, value, json.dumps(seguro), now_iso()))

    # ------------------------------------------------------------------ cache e vetores
    def cache_get(self, key: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM cache WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def cache_put(self, key: str, result: str, dependencies: str, dependency_hashes: str) -> None:
        with self.connection:
            self.connection.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,datetime('now'))",
                                    (key, result, dependencies, dependency_hashes))

    def vector_get(self, entity_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT content_hash, vector FROM vectors WHERE entity_id=?", (entity_id,)).fetchone()
        return dict(row) if row else None

    def vector_put(self, entity_id: str, digest: str, vector: str) -> None:
        with self.connection:
            self.connection.execute("INSERT OR REPLACE INTO vectors(entity_id, content_hash, vector) VALUES(?,?,?)",
                                    (entity_id, digest, vector))

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _row_values(entity: Entity) -> dict[str, Any]:
        values = entity.to_dict()
        for key in ("tags", "relations", "metadata"):
            values[key] = json.dumps(values[key], ensure_ascii=False, sort_keys=True)
        return values

    @staticmethod
    def _entity(row: sqlite3.Row) -> Entity:
        data = dict(row)
        for key in ("tags", "relations", "metadata"):
            data[key] = json.loads(data[key])
        return Entity(**data)


def open_storage(data_dir: str | Path, *, database_url: str | None = None, org_id: str | None = None,
                 apply_migrations: bool = True, defer_migrations: bool = False):
    """Abre o backend certo: PostgreSQL quando há `database_url` (ou NEXUS_DATABASE_URL), senão SQLite."""
    import os
    data_dir = Path(data_dir)
    url = database_url if database_url is not None else os.environ.get("NEXUS_DATABASE_URL")
    if url:
        from .pg_storage import PostgresStorage
        org = org_id or os.environ.get("NEXUS_ORG_ID")
        if not org:
            from .auth_runtime import build_auth_service
            auth = build_auth_service(data_dir)
            try:
                org = auth.instance_org_id()
            finally:
                auth.close()
        if not org:
            raise RuntimeError("PostgreSQL exige a organização dona: crie o dono (create-admin) ou defina NEXUS_ORG_ID.")
        return PostgresStorage(url, org, data_dir=data_dir)
    return Storage(data_dir / "agent.db", data_dir / "events.jsonl",
                   apply_migrations=apply_migrations, defer_migrations=defer_migrations)
