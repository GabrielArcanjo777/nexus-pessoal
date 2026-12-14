"""Migração SQLite → PostgreSQL com conferência por hash (o SQLite não é alterado).

Lê o banco de origem em modo somente leitura (`mode=ro`) e o `events.jsonl`, copia
linha a linha para a organização de destino e compara, tabela por tabela, contagem
e SHA-256 canônico dos dois lados. Se qualquer conferência falhar, a transação inteira
é desfeita: o destino fica como estava.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .pg_storage import _normalize, _require_driver, table_digest

_ENTITY_FIELDS = ("id", "kind", "title", "body", "status", "scope", "origin", "tags", "relations",
                  "metadata", "created_at", "updated_at")


def _canon_entity(row: dict[str, Any]) -> dict[str, Any]:
    data = {key: row[key] for key in _ENTITY_FIELDS}
    for key in ("tags", "relations", "metadata"):
        if isinstance(data[key], str):
            data[key] = json.loads(data[key])
    return data


def _canon_version(row: dict[str, Any]) -> dict[str, Any]:
    snapshot = row["snapshot"]
    return {"entity_id": row["entity_id"], "version": int(row["version"]), "content_hash": row["content_hash"],
            "snapshot": json.loads(snapshot) if isinstance(snapshot, str) else snapshot,
            "event_type": row["event_type"], "changed_at": row["changed_at"]}


def _read_source(data_dir: Path) -> dict[str, list[dict[str, Any]]]:
    db = data_dir / "agent.db"
    if not db.exists():
        raise FileNotFoundError(f"Banco de origem não encontrado: {db}")
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(row) for row in conn.execute(sql).fetchall()]
        source = {
            "entities": [_canon_entity(r) for r in rows("SELECT * FROM entities")],
            "entity_versions": [_canon_version(r) for r in rows("SELECT * FROM entity_versions")],
            "counters": rows("SELECT kind, value FROM counters"),
            "metrics": [{"name": r["name"], "value": float(r["value"]), "metadata": json.loads(r["metadata"]),
                         "created_at": r["created_at"]} for r in rows("SELECT * FROM metrics ORDER BY id")],
            "vectors": rows("SELECT entity_id, content_hash, vector FROM vectors"),
        }
    finally:
        conn.close()
    events: list[dict[str, Any]] = []
    log = data_dir / "events.jsonl"
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # linha cortada: o mesmo critério do Storage
    source["events"] = events
    return source


def _read_target(cur, org_id: str) -> dict[str, list[dict[str, Any]]]:
    def rows(sql: str) -> list[dict[str, Any]]:
        cur.execute(sql, (org_id,))
        return [dict(row) for row in cur.fetchall()]
    return {
        "entities": [_canon_entity(r) for r in rows("SELECT * FROM entities WHERE org_id=%s")],
        "entity_versions": [_canon_version(r) for r in rows("SELECT * FROM entity_versions WHERE org_id=%s")],
        "counters": [{"kind": r["kind"], "value": int(r["value"])} for r in rows("SELECT kind, value FROM counters WHERE org_id=%s")],
        "metrics": [{"name": r["name"], "value": float(r["value"]), "metadata": r["metadata"],
                     "created_at": r["created_at"]} for r in rows("SELECT * FROM metrics WHERE org_id=%s ORDER BY id")],
        "vectors": rows("SELECT entity_id, content_hash, vector FROM vectors WHERE org_id=%s"),
        "events": [r["event"] for r in rows("SELECT event FROM events WHERE org_id=%s ORDER BY seq")],
    }


def migrate_sqlite_to_postgres(data_dir: str | Path, dsn: str, org_id: str, *, dry_run: bool = False) -> dict[str, Any]:
    _require_driver()
    import psycopg
    from psycopg.rows import dict_row

    data_dir = Path(data_dir)
    source = _read_source(data_dir)
    report: dict[str, Any] = {"org_id": org_id, "dry_run": dry_run, "tables": {}, "ok": False}
    with psycopg.connect(dsn, autocommit=False, row_factory=dict_row) as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('nexus.org_id', %s, true)", (org_id,))
                cur.execute("SELECT COUNT(*) AS n FROM entities WHERE org_id=%s", (org_id,))
                if cur.fetchone()["n"]:
                    raise RuntimeError("A organização de destino já tem entidades; a migração não sobrescreve dados.")
                for e in source["entities"]:
                    cur.execute(
                        """INSERT INTO entities(org_id, id, kind, title, body, status, scope, origin, tags, relations,
                               metadata, created_at, updated_at, search)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                               setweight(to_tsvector('simple', %s), 'A') || setweight(to_tsvector('simple', %s), 'B')
                               || setweight(to_tsvector('simple', %s), 'C'))""",
                        (org_id, e["id"], e["kind"], e["title"], e["body"], e["status"], e["scope"], e["origin"],
                         json.dumps(e["tags"], ensure_ascii=False), json.dumps(e["relations"], ensure_ascii=False),
                         json.dumps(e["metadata"], ensure_ascii=False), e["created_at"], e["updated_at"],
                         _normalize(e["title"]), _normalize(" ".join(e["tags"])), _normalize(e["body"])))
                for v in source["entity_versions"]:
                    cur.execute(
                        """INSERT INTO entity_versions(org_id, entity_id, version, content_hash, snapshot, event_type, changed_at)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (org_id, v["entity_id"], v["version"], v["content_hash"],
                         json.dumps(v["snapshot"], ensure_ascii=False), v["event_type"], v["changed_at"]))
                for c in source["counters"]:
                    cur.execute("INSERT INTO counters(org_id, kind, value) VALUES (%s,%s,%s)", (org_id, c["kind"], c["value"]))
                for m in source["metrics"]:
                    cur.execute("INSERT INTO metrics(org_id, name, value, metadata, created_at) VALUES (%s,%s,%s,%s,%s)",
                                (org_id, m["name"], m["value"], json.dumps(m["metadata"]), m["created_at"]))
                for vec in source["vectors"]:
                    cur.execute("INSERT INTO vectors(org_id, entity_id, content_hash, vector) VALUES (%s,%s,%s,%s)",
                                (org_id, vec["entity_id"], vec["content_hash"], vec["vector"]))
                for event in source["events"]:
                    cur.execute("INSERT INTO events(org_id, event) VALUES (%s,%s)",
                                (org_id, json.dumps(event, ensure_ascii=False, sort_keys=True)))
                target = _read_target(cur, org_id)
            ok = True
            for table, rows in source.items():
                origem = {"rows": len(rows), "sha256": table_digest(rows)}
                destino = {"rows": len(target[table]), "sha256": table_digest(target[table])}
                igual = origem == destino
                ok = ok and igual
                report["tables"][table] = {"source": origem, "target": destino, "match": igual}
            report["ok"] = ok
            if not ok:
                raise RuntimeError("Conferência por hash falhou; nada foi gravado no destino.")
            if dry_run:
                conn.rollback()
            else:
                conn.commit()
        except Exception as error:
            conn.rollback()
            report["error"] = str(error)
            report["ok"] = False
    return report


__all__ = ["migrate_sqlite_to_postgres"]
