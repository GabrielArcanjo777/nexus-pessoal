from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .models import now_iso
from .runtime import ModelProvider


QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, payload TEXT NOT NULL,
 status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3,
 result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(task_id, payload)
);
"""


class PersistentJobQueue:
    def __init__(self, path: str | Path):
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(QUEUE_SCHEMA)
        self.lock = threading.Lock()
        with self.connection:
            self.connection.execute("UPDATE jobs SET status='pending' WHERE status='running'")

    def close(self) -> None:
        connection = getattr(self, "connection", None)
        if connection is not None:
            connection.close()
            self.connection = None

    def __enter__(self) -> "PersistentJobQueue":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def enqueue(self, task_id: str, payload: dict, max_attempts: int = 3) -> int:
        encoded = json.dumps(payload, sort_keys=True)
        with self.lock, self.connection:
            self.connection.execute("INSERT OR IGNORE INTO jobs(task_id,payload,status,max_attempts,created_at,updated_at) VALUES(?,?,'pending',?,?,?)", (task_id, encoded, max_attempts, now_iso(), now_iso()))
            row = self.connection.execute("SELECT id FROM jobs WHERE task_id=? AND payload=?", (task_id, encoded)).fetchone()
        return row["id"]

    def claim(self) -> dict | None:
        with self.lock, self.connection:
            row = self.connection.execute("SELECT * FROM jobs WHERE status='pending' AND attempts < max_attempts ORDER BY id LIMIT 1").fetchone()
            if not row:
                return None
            self.connection.execute("UPDATE jobs SET status='running',attempts=attempts+1,updated_at=? WHERE id=?", (now_iso(), row["id"]))
        return {**dict(row), "payload": json.loads(row["payload"])}

    def finish(self, job_id: int, result: dict) -> None:
        with self.lock, self.connection:
            self.connection.execute("UPDATE jobs SET status='completed',result=?,updated_at=? WHERE id=?", (json.dumps(result), now_iso(), job_id))

    def fail(self, job_id: int, error: str) -> None:
        with self.lock, self.connection:
            row = self.connection.execute("SELECT attempts,max_attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
            status = "failed" if row["attempts"] >= row["max_attempts"] else "pending"
            self.connection.execute("UPDATE jobs SET status=?,error=?,updated_at=? WHERE id=?", (status, error[:2000], now_iso(), job_id))

    def cancel(self, job_id: int) -> None:
        with self.lock, self.connection:
            self.connection.execute("UPDATE jobs SET status='cancelled',updated_at=? WHERE id=? AND status='pending'", (now_iso(), job_id))

    def get(self, job_id: int) -> dict:
        row = self.connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row)


@dataclass(slots=True)
class AgentRole:
    name: str
    provider: ModelProvider
    instruction: str

    def run(self, payload: str, context: dict) -> str:
        return self.provider.execute(f"{self.instruction}\n\n{payload}", context)


class MultiAgentPipeline:
    def __init__(self, planner: AgentRole, executor: AgentRole, verifier: AgentRole, memory_writer: AgentRole):
        self.roles = [planner, executor, verifier, memory_writer]

    def run(self, request: str, context: dict) -> dict[str, str]:
        outputs = {}
        current = request
        for role in self.roles:
            current = role.run(current, context)
            outputs[role.name] = current
        return outputs


class WorkerPool:
    def __init__(self, queue: PersistentJobQueue, handler: Callable[[dict], dict], concurrency: int = 2):
        self.queue, self.handler, self.concurrency = queue, handler, max(1, concurrency)

    def drain(self) -> int:
        jobs = []
        while (job := self.queue.claim()) is not None:
            jobs.append(job)
        with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
            future_jobs = {executor.submit(self.handler, job["payload"]): job for job in jobs}
            for future in as_completed(future_jobs):
                job = future_jobs[future]
                try:
                    self.queue.finish(job["id"], future.result())
                except Exception as error:
                    self.queue.fail(job["id"], str(error))
        return len(jobs)

