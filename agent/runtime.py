from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .context import ContextCompiler
from .config import Settings
from .delta import DeltaWriter
from .state import StateEngine
from .storage import Storage
from .tools import LocalTools
from .verifier import DeterministicVerifier


class ModelProvider(ABC):
    @abstractmethod
    def execute(self, prompt: str, context: dict[str, Any]) -> str: ...

    def estimate_cost(self, input_tokens: int, output_tokens: int = 0) -> float:
        return 0.0

    def capabilities(self) -> set[str]:
        return {"text"}


class MockModel(ModelProvider):
    def execute(self, prompt: str, context: dict[str, Any]) -> str:
        return f"MOCK_OK: {prompt} | contexto={context.get('token_estimate', 0)} tokens"


@dataclass(slots=True)
class Route:
    target: str
    reason: str


class RuleRouter:
    def route(self, request: str) -> Route:
        text = request.lower()
        if any(x in text for x in ("estado", "tarefas", "checkpoint", "listar")):
            return Route("deterministic", "consulta de estado")
        if any(x in text for x in ("arquivo", "buscar", "git", "hash")):
            return Route("tool", "operação local")
        return Route("model", "tarefa semântica")


class FileCache:
    def __init__(self, storage: Storage, tools: LocalTools):
        self.storage, self.tools = storage, tools

    def get(self, key: str) -> str | None:
        row = self.storage.cache_get(key)
        if not row:
            return None
        deps, hashes = json.loads(row["dependencies"]), json.loads(row["dependency_hashes"])
        if any(not (self.tools.root / dep).exists() or self.tools.file_hash(dep) != hashes[dep] for dep in deps):
            return None
        return row["result"]

    def put(self, query: str, result: str, dependencies: list[str]) -> str:
        key = hashlib.sha256(query.encode()).hexdigest()
        hashes = {dep: self.tools.file_hash(dep) for dep in dependencies}
        self.storage.cache_put(key, result, json.dumps(dependencies), json.dumps(hashes))
        return key


class Orchestrator:
    def __init__(self, storage: Storage, root: str | Path, model: ModelProvider | None = None, settings: Settings | None = None):
        self.storage = storage
        self.settings = settings or Settings()
        self.state = StateEngine(storage)
        self.compiler = ContextCompiler(storage)
        self.tools = LocalTools(root)
        self.model = model or MockModel()
        self.router = RuleRouter()
        self.deltas = DeltaWriter(storage)
        self.verifier = DeterministicVerifier(root)

    def run(self, request: str, task_id: str, goal: str, max_context_tokens: int | None = None) -> dict[str, Any]:
        route = self.router.route(request)
        if route.target == "deterministic":
            result = {"tasks": [x.to_dict() for x in self.storage.list("task")]}
        elif route.target == "tool":
            result = {"files": self.tools.list_files()}
        else:
            budget = max_context_tokens or (self.settings.max_context_tokens - self.settings.reserved_output_tokens)
            package = self.compiler.compile(task_id, goal, budget, max_memory_tokens=self.settings.max_memory_tokens, max_file_tokens=self.settings.max_file_tokens)
            result = {"response": self.model.execute(request, package.to_dict()), "context": package.to_dict()}
            self.storage.metric("model_calls", 1, {"route": route.reason})
        self.storage.append_event("execution_completed", task_id, {"request": request, "route": route.target})
        self.deltas.write(updates=[f"{task_id}: execution_completed"], next_action="Review result")
        if route.target == "model" and self.settings.checkpoint_after_model_call:
            checkpoint = self.state.checkpoint(goal, task_id, "Revisar resultado e definir próxima ação")
            result["checkpoint_id"] = checkpoint.id
        return {"route": asdict(route), "result": result}
