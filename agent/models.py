from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class Entity:
    id: str
    kind: str
    title: str
    body: str = ""
    status: str = "active"
    scope: str = "project"
    origin: str = "user"
    tags: list[str] = field(default_factory=list)
    relations: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ContextPackage:
    current_task: dict[str, Any]
    goal: str
    relevant_files: list[dict[str, Any]] = field(default_factory=list)
    relevant_decisions: list[dict[str, Any]] = field(default_factory=list)
    relevant_facts: list[dict[str, Any]] = field(default_factory=list)
    relevant_bugs: list[dict[str, Any]] = field(default_factory=list)
    previous_checkpoint: dict[str, Any] | None = None
    constraints: list[str] = field(default_factory=list)
    token_estimate: int = 0
    omitted_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

