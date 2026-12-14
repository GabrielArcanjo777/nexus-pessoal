from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .models import Entity


class MemoryPolicy:
    def classify(self, entity: Entity, hot_ids: set[str] | None = None, warm_days: int = 30) -> str:
        if entity.id in (hot_ids or set()) or entity.status in {"in_progress", "blocked"}:
            return "hot"
        updated = datetime.fromisoformat(entity.updated_at)
        return "warm" if updated >= datetime.now(UTC) - timedelta(days=warm_days) else "cold"

    def partition(self, entities: list[Entity], hot_ids: set[str] | None = None) -> dict[str, list[str]]:
        output = {"hot": [], "warm": [], "cold": []}
        for entity in entities:
            output[self.classify(entity, hot_ids)].append(entity.id)
        return output

