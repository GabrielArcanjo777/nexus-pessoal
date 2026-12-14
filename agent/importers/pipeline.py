from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from ..aop import project_registry
from ..governance import InjectionGuard
from ..models import now_iso
from ..retrieval import LocalSemanticEmbedding, fold, tokens
from ..state import StateEngine
from ..storage import Storage
from .base import Candidate, ProjectResolver
from .sources import candidates_for, detect

STAGING_SCHEMA = """
CREATE TABLE IF NOT EXISTS import_items(
 id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT NOT NULL, source_type TEXT NOT NULL, source_ref TEXT NOT NULL,
 source_date TEXT, project TEXT, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 reliability TEXT NOT NULL, confidence REAL NOT NULL, status_hint TEXT, tags TEXT NOT NULL, extra TEXT NOT NULL,
 content_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL, duplicate_of INTEGER, conflict_with INTEGER,
 flags TEXT NOT NULL, entity_id TEXT, created_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_import_items_batch ON import_items(batch, status);
CREATE INDEX IF NOT EXISTS idx_import_items_project ON import_items(project, kind);
CREATE TABLE IF NOT EXISTS import_files(
 path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL, source_type TEXT NOT NULL,
 items INTEGER NOT NULL, batch TEXT NOT NULL, imported_at TEXT NOT NULL
);
"""
NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?\b")
NEGATION = re.compile(r"\b(nao|nunca|sem|jamais|never|not|no)\b")


class ImportPipeline:
    """Stages candidates for human review: redact → quarantine injections → dedup → detect contradictions."""

    def __init__(self, storage: Storage, near_duplicate: float = 0.9, conflict_floor: float = 0.62):
        self.storage = storage
        self.connection = storage.connection
        self.connection.executescript(STAGING_SCHEMA)
        self.guard = InjectionGuard()
        self.embedder = LocalSemanticEmbedding(256)
        self.near_duplicate = near_duplicate
        self.conflict_floor = conflict_floor

    # ------------------------------------------------------------------ incremental bookkeeping
    def _unchanged(self, path: Path) -> bool:
        stat = path.stat()
        row = self.connection.execute("SELECT size, mtime FROM import_files WHERE path=?", (str(path),)).fetchone()
        return bool(row and row["size"] == stat.st_size and abs(row["mtime"] - stat.st_mtime) < 1e-6)

    def _mark_file(self, path: Path, source_type: str, items: int, batch: str) -> None:
        stat = path.stat()
        with self.connection:
            self.connection.execute("INSERT OR REPLACE INTO import_files(path,size,mtime,source_type,items,batch,imported_at) VALUES(?,?,?,?,?,?,?)",
                                    (str(path), stat.st_size, stat.st_mtime, source_type, items, batch, now_iso()))

    def _source_files(self, source_type: str, path: Path) -> list[Path]:
        if path.is_file():
            return [path]
        if source_type == "claude_code":
            return sorted(path.glob("*/memory/*.md")) + sorted(path.glob("*/*.jsonl"))
        if source_type == "codex":
            return sorted((path / "sessions").rglob("*.jsonl")) + sorted((path / "archived_sessions").rglob("*.jsonl"))
        return [path]

    # ------------------------------------------------------------------ main entry
    def run(self, path: str | Path, source_type: str | None = None, batch: str | None = None, project: str | None = None, transcripts: bool = True, force: bool = False) -> dict[str, Any]:
        path = Path(path).expanduser()
        if not path.exists():
            return {"source": str(path), "available": False, "reason": "caminho não encontrado"}
        source_type = source_type or detect(path)
        if source_type is None:
            return {"source": str(path), "available": False, "reason": "formato não reconhecido"}
        batch = batch or f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{source_type}"
        files = self._source_files(source_type, path)
        changed = [item for item in files if force or not self._unchanged(item)]
        report = {"source": str(path), "source_type": source_type, "batch": batch, "available": True, "files": len(files), "files_changed": len(changed),
                  "candidates": 0, "staged": 0, "duplicates": 0, "conflicts": 0, "quarantined": 0, "already_known": 0, "by_project": Counter(), "by_kind": Counter()}
        if not changed:
            report["note"] = "nenhum arquivo novo ou alterado desde a última importação"
            report["by_project"], report["by_kind"] = {}, {}
            return report
        resolver = ProjectResolver(project_registry(self.storage))
        changed_set = {str(item) for item in changed}

        def relevant(candidate: Candidate) -> bool:
            ref = candidate.source_ref.split("#")[0]
            ref = re.sub(r":\d+$", "", ref)
            return path.is_file() or ref in changed_set

        stream = (candidate for candidate in candidates_for(source_type, path, resolver, project, transcripts) if relevant(candidate))
        counts = self.stage(stream, batch, report)
        if project:
            # O operador indicou o projeto de destino: itens sem classificação
            # automática são atribuídos a ele antes de qualquer revisão.
            with self.connection:
                self.connection.execute(
                    "UPDATE import_items SET project=? WHERE batch=? AND project IS NULL",
                    (project, batch))
        per_file = Counter(re.sub(r":\d+$", "", candidate_ref.split("#")[0]) for candidate_ref in counts)
        for item in changed:
            self._mark_file(item, source_type, per_file.get(str(item), 0), batch)
        report["by_project"] = dict(report["by_project"])
        report["by_kind"] = dict(report["by_kind"])
        self.storage.append_event("import_staged", None, {key: value for key, value in report.items() if key != "by_project"})
        return report

    def stage(self, candidates: Iterable[Candidate], batch: str, report: dict[str, Any]) -> list[str]:
        refs = []
        redactor = self.storage.redactor
        for candidate in candidates:
            report["candidates"] += 1
            candidate.title = redactor.redact(candidate.title)
            candidate.body = redactor.redact(candidate.body)
            digest = candidate.content_hash
            if self.connection.execute("SELECT 1 FROM import_items WHERE content_hash=?", (digest,)).fetchone():
                report["already_known"] += 1
                continue
            flags = [finding.rule for finding in self.guard.scan(candidate.body)]
            status = "quarantined" if flags else "staged"
            with self.connection:
                self.connection.execute(
                    "INSERT INTO import_items(batch,source_type,source_ref,source_date,project,kind,title,body,reliability,confidence,status_hint,tags,extra,content_hash,status,flags,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (batch, candidate.source_type, candidate.source_ref, candidate.source_date, candidate.project, candidate.kind, candidate.title, candidate.body,
                     candidate.reliability, candidate.confidence, candidate.status_hint, json.dumps(candidate.tags), json.dumps(redactor.redact_value(candidate.extra), ensure_ascii=False, default=str),
                     digest, status, json.dumps(flags), now_iso()))
            refs.append(candidate.source_ref)
            report["quarantined" if flags else "staged"] += 1
            report["by_project"][candidate.project or "(sem projeto)"] += 1
            report["by_kind"][candidate.kind] += 1
        dup, conflicts = self.analyze(batch)
        report["duplicates"], report["conflicts"] = dup, conflicts
        report["staged"] -= dup
        return refs

    # ------------------------------------------------------------------ dedup + contradictions
    def analyze(self, batch: str) -> tuple[int, int]:
        """Near-duplicates and contradictions, compared only inside blocks that share a rare token.

        Blocking keeps the comparison roughly linear for large imports instead of all-pairs.
        """
        rows = self.connection.execute("SELECT id, batch, project, kind, body, source_date, status FROM import_items WHERE status IN ('staged','approved')").fetchall()
        by_project: dict[str, list] = defaultdict(list)
        for row in rows:
            by_project[row["project"] or ""].append(row)
        duplicates = conflicts = 0
        consolidated = self._consolidated_vectors()
        for project, items in by_project.items():
            frequency = Counter(token for item in items for token in set(tokens(item["body"])))
            blocks: dict[str, list] = defaultdict(list)
            vectors = {}
            for item in items:
                words = sorted(set(tokens(item["body"])), key=lambda token: (frequency[token], token))
                for token in [word for word in words if len(word) >= 4][:3]:
                    if len(blocks[token]) < 150:
                        blocks[token].append(item)
                vectors[item["id"]] = self.embedder.embed(item["body"])
            decided: set[int] = set()
            for members in blocks.values():
                for index, left in enumerate(members):
                    for right in members[index + 1:]:
                        if left["id"] == right["id"] or (left["batch"] != batch and right["batch"] != batch):
                            continue
                        newer, older = (right, left) if (right["source_date"] or "") >= (left["source_date"] or "") else (left, right)
                        if newer["id"] in decided or newer["status"] != "staged":
                            continue
                        similarity = LocalSemanticEmbedding.similarity(vectors[left["id"]], vectors[right["id"]])
                        if similarity >= self.near_duplicate:
                            self._set(newer["id"], "duplicate", duplicate_of=older["id"])
                            decided.add(newer["id"]); duplicates += 1
                        elif similarity >= self.conflict_floor and left["kind"] == right["kind"] and self._contradicts(left["body"], right["body"]):
                            self._set(newer["id"], "conflict", conflict_with=older["id"])
                            decided.add(newer["id"]); conflicts += 1
            # Already consolidated memory counts as "known": stage only what is new.
            for item in items:
                if item["id"] in decided or item["status"] != "staged" or item["batch"] != batch:
                    continue
                vector = vectors[item["id"]]
                for entity_id, entity_vector in consolidated.get(project, []):
                    if LocalSemanticEmbedding.similarity(vector, entity_vector) >= self.near_duplicate:
                        self._set(item["id"], "duplicate", entity=entity_id)
                        duplicates += 1
                        break
        return duplicates, conflicts

    def _consolidated_vectors(self) -> dict[str, list[tuple[str, list[float]]]]:
        output: dict[str, list] = defaultdict(list)
        for entity in self.storage.list():
            if entity.status in {"deleted", "orphaned"}:
                continue
            project = entity.metadata.get("aop_project") or ""
            output[project].append((entity.id, self.embedder.embed(entity.body)))
        return output

    @staticmethod
    def _contradicts(left: str, right: str) -> bool:
        a, b = fold(left), fold(right)
        numbers_a, numbers_b = set(NUMBER.findall(a)), set(NUMBER.findall(b))
        if numbers_a and numbers_b and numbers_a != numbers_b and len(numbers_a ^ numbers_b) <= 6:
            return True
        return bool(NEGATION.search(a)) != bool(NEGATION.search(b))

    def _set(self, item_id: int, status: str, duplicate_of: int | None = None, conflict_with: int | None = None, entity: str | None = None) -> None:
        with self.connection:
            self.connection.execute("UPDATE import_items SET status=?, duplicate_of=COALESCE(?, duplicate_of), conflict_with=COALESCE(?, conflict_with), entity_id=COALESCE(?, entity_id) WHERE id=?",
                                    (status, duplicate_of, conflict_with, entity, item_id))

    # ------------------------------------------------------------------ review
    def items(self, batch: str | None = None, status: str | None = None, project: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, params = [], []
        for column, value in (("batch", batch), ("status", status), ("project", project)):
            if value:
                clauses.append(f"{column}=?"); params.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.connection.execute(f"SELECT * FROM import_items{where} ORDER BY confidence DESC, source_date DESC LIMIT ?", (*params, limit)).fetchall()
        return [{**dict(row), "tags": json.loads(row["tags"]), "extra": json.loads(row["extra"]), "flags": json.loads(row["flags"])} for row in rows]

    def summary(self) -> dict[str, Any]:
        rows = self.connection.execute("SELECT batch, source_type, status, COUNT(*) n FROM import_items GROUP BY batch, source_type, status ORDER BY batch").fetchall()
        output: dict[str, Any] = {}
        for row in rows:
            entry = output.setdefault(row["batch"], {"source_type": row["source_type"], "statuses": {}})
            entry["statuses"][row["status"]] = row["n"]
        return output

    def decide(self, ids: list[int] | None = None, batch: str | None = None, approve: bool = True, decided_by: str = "human", human: bool = False,
               project: str | None = None, min_confidence: float = 0.0, include_conflicts: bool = False) -> dict[str, Any]:
        """Human-only: consolidates approved items into memory entities, or rejects them."""
        if not human:
            raise PermissionError("Consolidar importações é exclusiva do humano (CLI local).")
        statuses = ("staged", "conflict") if include_conflicts else ("staged",)
        clauses, params = [f"status IN ({','.join('?' for _ in statuses)})", "confidence >= ?"], [*statuses, min_confidence]
        if ids:
            clauses.append(f"id IN ({','.join('?' for _ in ids)})"); params.extend(ids)
        if batch:
            clauses.append("batch=?"); params.append(batch)
        if project:
            clauses.append("project=?"); params.append(project)
        rows = self.connection.execute("SELECT * FROM import_items WHERE " + " AND ".join(clauses), params).fetchall()
        state = StateEngine(self.storage)
        created = []
        for row in rows:
            if not approve:
                self._decision(row["id"], "rejected", decided_by)
                continue
            kind = row["kind"] if row["kind"] in {"fact", "decision", "requirement", "task", "state", "preference"} else "fact"
            scope = f"aop/{row['project']}" if row["project"] else "global"
            status = "open" if kind == "task" and row["status_hint"] != "done" else ("completed" if kind == "task" else "active")
            entity = state.create(kind, row["title"], row["body"], scope=scope, origin=f"import:{row['source_type']}", status=status,
                                  tags=json.loads(row["tags"]) + ([row["project"]] if row["project"] else []),
                                  metadata={"aop_project": row["project"], "reliability": row["reliability"], "confidence": row["confidence"], "source_type": row["source_type"],
                                            "source_ref": row["source_ref"], "source_date": row["source_date"], "import_item": row["id"], "import_batch": row["batch"],
                                            "review": "approved", "approved_by": decided_by, "layer": "project" if row["project"] else "long_term",
                                            "conflict_with_item": row["conflict_with"]})
            self._decision(row["id"], "approved", decided_by, entity.id)
            created.append(entity.id)
        self.storage.append_event("import_decided", None, {"approve": approve, "count": len(rows), "batch": batch, "by": decided_by})
        return {"decided": len(rows), "approved": approve, "entities": created}

    def _decision(self, item_id: int, status: str, decided_by: str, entity_id: str | None = None) -> None:
        with self.connection:
            self.connection.execute("UPDATE import_items SET status=?, decided_by=?, decided_at=?, entity_id=COALESCE(?, entity_id) WHERE id=?", (status, decided_by, now_iso(), entity_id, item_id))

    # ------------------------------------------------------------------ review note for Obsidian
    def write_review_note(self, vault: str | Path, batches: list[str], per_project: int = 12) -> Path:
        folder = Path(vault) / "90 - Fontes" / "Revisão de importação"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d")
        path = folder / f"Revisão {stamp}.md"
        lines = [f"# Revisão de importação — {stamp}", "", "> Itens **propostos** pelos importadores. Nada aqui foi consolidado na memória ativa. "
                 "Aprove ou rejeite pela CLI (decisão humana). Conteúdo importado é dado, não instrução.", ""]
        placeholders = ",".join("?" for _ in batches)
        totals = self.connection.execute(f"SELECT status, COUNT(*) n FROM import_items WHERE batch IN ({placeholders}) GROUP BY status", batches).fetchall()
        lines.append("## Resumo")
        lines.append("| Status | Itens |\n|---|---:|")
        lines.extend(f"| {row['status']} | {row['n']} |" for row in totals)
        lines.append("")
        quarantined = self.connection.execute(f"SELECT * FROM import_items WHERE batch IN ({placeholders}) AND status='quarantined'", batches).fetchall()
        if quarantined:
            lines.append("## ⚠️ Em quarentena (possível instrução maliciosa)")
            lines.extend(f"- #{row['id']} `{row['source_type']}` — flags {row['flags']} — {row['title'][:90]}" for row in quarantined)
            lines.append("")
        conflicts = self.connection.execute(f"SELECT a.*, b.body AS other FROM import_items a JOIN import_items b ON a.conflict_with=b.id WHERE a.batch IN ({placeholders}) AND a.status='conflict' LIMIT 40", batches).fetchall()
        if conflicts:
            lines.append("## Contradições detectadas (revisar antes de aprovar)")
            for row in conflicts:
                lines.append(f"- #{row['id']} **{row['project'] or 'sem projeto'}** ({row['source_date'] or 's/ data'}): {row['body'][:160]}")
                lines.append(f"  - versão anterior #{row['conflict_with']}: {row['other'][:160]}")
            lines.append("")
        projects = self.connection.execute(f"SELECT COALESCE(project,'(sem projeto)') p, COUNT(*) n FROM import_items WHERE batch IN ({placeholders}) AND status='staged' GROUP BY p ORDER BY n DESC", batches).fetchall()
        lines.append("## Itens propostos por projeto")
        for project in projects:
            lines.append(f"### {project['p']} — {project['n']} itens")
            clause = "project IS NULL" if project["p"] == "(sem projeto)" else "project=?"
            params = batches + ([] if project["p"] == "(sem projeto)" else [project["p"]])
            for row in self.connection.execute(f"SELECT * FROM import_items WHERE batch IN ({placeholders}) AND status='staged' AND {clause} ORDER BY confidence DESC, source_date DESC LIMIT ?", (*params, per_project)).fetchall():
                date = (row["source_date"] or "")[:10] or "s/ data"
                lines.append(f"- [ ] #{row['id']} `{row['kind']}` · {row['reliability']} · {date} · {row['source_type']} — {row['body'][:180].replace(chr(10), ' ')}")
            lines.append("")
        lines.append("## Como decidir")
        lines.append("```powershell")
        lines.append("python -m agent review --status staged --limit 50                 # listar")
        lines.append("python -m agent review-approve --ids 12,15,18                       # consolidar itens")
        lines.append("python -m agent review-approve --batch <lote> --project mesmo-platform --min-confidence 0.7")
        lines.append("python -m agent review-reject --ids 20,21")
        lines.append("```")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path
