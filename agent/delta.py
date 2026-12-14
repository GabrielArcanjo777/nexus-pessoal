from __future__ import annotations

from .storage import Storage


class DeltaWriter:
    def __init__(self, storage: Storage):
        self.storage = storage

    def write(self, additions: list[str] | None = None, updates: list[str] | None = None, next_action: str = "") -> dict:
        delta = {"additions": additions or [], "updates": updates or [], "next": next_action}
        self.storage.append_event("delta_written", None, delta)
        return delta

    def since(self, event_index: int = 0) -> list[dict]:
        return [event for event in self.storage.events()[event_index:] if event["event"] == "delta_written"]

