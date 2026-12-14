"""Agent Orchestration do NEXUS (item 10 da secao 16 do Excellence Engine).

Camada ACIMA do que ja existe; nao substitui nada:

- ``agent.agents`` continua sendo a fonte de papeis, permissoes e ``HUMAN_ONLY``.
  Toda operacao declarada num plano passa por ``agents.authorize``.
- ``agent.orchestration`` continua com a fila persistente, o ``MultiAgentPipeline``
  (cadeia linear fixa) e o ``WorkerPool`` (paralelismo sem nocao de dependencia).
  Um agente executavel aqui e qualquer objeto com ``run(payload, context) -> str``,
  o mesmo contrato de ``orchestration.AgentRole``, ou um callable equivalente.

O que esta camada acrescenta: plano com subtarefas atribuidas a agentes de papel
conhecido, validacao completa ANTES de executar (conflito de arquivo, paralelismo
sem justificativa, dependencia em paralelo, HUMAN_ONLY, contexto de outro
projeto), handoffs explicitos, etapa de revisao por agente distinto dos autores,
pontos de aprovacao humana e um registro append-only de resultados.

Regra central: paralelismo e excecao. Sem ``ParallelGroup`` justificado, tudo
roda em sequencia. "Nao criar multiplos agentes apenas para parecer mais
sofisticado."
"""
from __future__ import annotations

import copy
import json
import posixpath
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .agents import HUMAN_ONLY, authorize, get_role
from .models import now_iso

#: Papeis que podem editar arquivos. Planner e reviewer tem nos proprios limites
#: (agents.ROLES) "nao executa alteracoes" e "nao altera codigo".
WRITE_ROLES = frozenset({"executor", "documenter"})
#: Ganhos que justificam paralelismo (secao 10: "ganho real de qualidade ou velocidade").
PARALLEL_GAINS = frozenset({"speed", "quality"})
MIN_JUSTIFICATION = 20


class PlanRejected(ValueError):
    """Plano recusado antes de qualquer execucao. ``reasons`` lista todos os motivos."""

    def __init__(self, reasons: list[str]):
        self.reasons = list(reasons)
        super().__init__("Plano recusado: " + "; ".join(self.reasons))


@dataclass(frozen=True, slots=True)
class SubTask:
    id: str
    agent: str                    # identidade do agente (um agente = uma especialidade)
    role: str                     # papel em agents.ROLES
    objective: str
    project: str
    writes: tuple[str, ...] = ()  # arquivos que ESTE agente editara; exclusivos
    reads: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    context_keys: tuple[str, ...] = ()
    requires_approval: bool = False


@dataclass(frozen=True, slots=True)
class ParallelGroup:
    subtasks: tuple[str, ...]
    gain: str                     # "speed" ou "quality"
    justification: str


@dataclass(frozen=True, slots=True)
class ReviewStep:
    agent: str
    role: str = "reviewer"


@dataclass(frozen=True, slots=True)
class Plan:
    task_id: str
    objective: str                # objetivo original; o coordenador o repassa intacto
    project: str
    subtasks: tuple[SubTask, ...]
    review: ReviewStep
    parallel: tuple[ParallelGroup, ...] = ()


@dataclass(slots=True)
class Handoff:
    from_subtask: str
    to_subtask: str
    from_agent: str
    to_agent: str
    output: str
    files: tuple[str, ...]


def normalize_path(path: str) -> str:
    """Forma canonica para comparar arquivos. Recusa caminho absoluto ou que escape da raiz."""
    raw = str(path).replace("\\", "/").strip()
    if not raw or raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise ValueError(f"caminho precisa ser relativo ao repositorio: {path!r}")
    norm = posixpath.normpath(raw)
    if norm == ".." or norm.startswith("../") or norm == ".":
        raise ValueError(f"caminho fora do repositorio: {path!r}")
    # Windows e macOS sao case-insensitive: a.py e A.py sao o mesmo arquivo.
    return norm.lower()


# --------------------------------------------------------------------------- contexto


class ContextBroker:
    """Contexto compartilhado com controle: separado por projeto, entregue por copia.

    Nao existe consulta global: ``view`` so enxerga o projeto pedido, entao uma
    chave de outro projeto simplesmente nao existe para a subtarefa.
    """

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def put(self, project: str, key: str, value: Any) -> None:
        with self._lock:
            self._store.setdefault(project, {})[key] = copy.deepcopy(value)

    def has(self, project: str, key: str) -> bool:
        with self._lock:
            return key in self._store.get(project, {})

    def view(self, project: str, keys: tuple[str, ...]) -> dict[str, Any]:
        with self._lock:
            scoped = self._store.get(project, {})
            missing = [key for key in keys if key not in scoped]
            if missing:
                raise KeyError(f"contexto {missing} nao existe no projeto {project!r}")
            return {key: copy.deepcopy(scoped[key]) for key in keys}


# --------------------------------------------------------------------------- registro


class ResultLedger:
    """Registro append-only. Uma linha JSON completa por evento, escrita sob lock.

    Falha de agente vira um evento ``subtask_failed``; nunca uma linha parcial.
    """

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.events: list[dict] = []
        self._lock = threading.Lock()

    def record(self, task_id: str, event: str, **data: Any) -> dict:
        entry = {"at": now_iso(), "task_id": task_id, "event": event, **data}
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True, default=str)
        with self._lock:
            self.events.append(json.loads(line))
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        return entry

    def for_task(self, task_id: str) -> list[dict]:
        with self._lock:
            return [e for e in self.events if e["task_id"] == task_id]


# --------------------------------------------------------------------------- validacao


def _depends_transitively(subtasks: dict[str, SubTask], start: str, target: str) -> bool:
    stack, seen = list(subtasks[start].depends_on), set()
    while stack:
        current = stack.pop()
        if current == target:
            return True
        if current in seen or current not in subtasks:
            continue
        seen.add(current)
        stack.extend(subtasks[current].depends_on)
    return False


def validate_plan(plan: Plan, broker: ContextBroker | None = None) -> None:
    """Recusa o plano antes da execucao. Reune todos os motivos em ``PlanRejected``."""
    reasons: list[str] = []
    if not plan.objective.strip():
        reasons.append("objetivo original vazio")
    if not plan.subtasks:
        reasons.append("plano sem subtarefas")

    by_id: dict[str, SubTask] = {}
    for sub in plan.subtasks:
        if sub.id in by_id:
            reasons.append(f"subtarefa duplicada: {sub.id}")
        by_id[sub.id] = sub

    agent_roles: dict[str, str] = {}
    owners: dict[str, str] = {}
    for sub in plan.subtasks:
        try:
            get_role(sub.role)
        except KeyError as error:
            reasons.append(f"{sub.id}: {error.args[0]}")
            continue
        if not sub.objective.strip():
            reasons.append(f"{sub.id}: sem objetivo")
        # Um agente, uma especialidade: o mesmo agente nao troca de papel no meio da tarefa.
        previous = agent_roles.setdefault(sub.agent, sub.role)
        if previous != sub.role:
            reasons.append(f"agente {sub.agent!r} declarado com dois papeis: {previous} e {sub.role}")
        if sub.project != plan.project:
            reasons.append(f"{sub.id}: projeto {sub.project!r} difere do projeto da tarefa {plan.project!r}")
        for operation in sub.operations:
            if operation in HUMAN_ONLY:
                reasons.append(f"{sub.id}: '{operation}' e HUMAN_ONLY e e recusada para todo papel")
                continue
            try:
                authorize(sub.role, operation)
            except PermissionError as error:
                reasons.append(f"{sub.id}: {error}")
        if sub.writes and sub.role not in WRITE_ROLES:
            reasons.append(f"{sub.id}: papel {sub.role!r} nao edita arquivos")
        for path in sub.writes:
            try:
                key = normalize_path(path)
            except ValueError as error:
                reasons.append(f"{sub.id}: {error}")
                continue
            owner = owners.get(key)
            if owner is not None and owner != sub.id:
                reasons.append(f"conflito de arquivo: {key} editado por {owner} e {sub.id}")
            owners.setdefault(key, sub.id)
        for dep in sub.depends_on:
            if dep not in by_id:
                reasons.append(f"{sub.id}: depende de subtarefa inexistente {dep}")
        if broker is not None:
            for key in sub.context_keys:
                if not broker.has(plan.project, key):
                    reasons.append(f"{sub.id}: contexto {key!r} nao existe no projeto {plan.project!r}")

    for sub_id in by_id:
        if _depends_transitively(by_id, sub_id, sub_id):
            reasons.append(f"dependencia circular envolvendo {sub_id}")

    grouped: dict[str, int] = {}
    for index, group in enumerate(plan.parallel):
        if len(set(group.subtasks)) < 2:
            reasons.append(f"grupo paralelo {index}: precisa de ao menos duas subtarefas")
        if group.gain not in PARALLEL_GAINS:
            reasons.append(f"grupo paralelo {index}: ganho {group.gain!r} nao e {sorted(PARALLEL_GAINS)}")
        if len(group.justification.strip()) < MIN_JUSTIFICATION:
            reasons.append(f"grupo paralelo {index}: paralelismo sem justificativa escrita")
        for sub_id in group.subtasks:
            if sub_id not in by_id:
                reasons.append(f"grupo paralelo {index}: subtarefa inexistente {sub_id}")
            elif sub_id in grouped:
                reasons.append(f"{sub_id} esta em dois grupos paralelos")
            grouped[sub_id] = index
        members = [s for s in group.subtasks if s in by_id]
        for a in members:
            for b in members:
                if a != b and _depends_transitively(by_id, a, b):
                    reasons.append(f"grupo paralelo {index}: {a} depende de {b}; nao rodam em paralelo")
        if len({by_id[s].agent for s in members}) < len(members):
            reasons.append(f"grupo paralelo {index}: o mesmo agente em duas subtarefas simultaneas")

    if plan.review.role != "reviewer":
        reasons.append("etapa de revisao precisa do papel 'reviewer'")
    else:
        try:
            authorize(plan.review.role, "review_verdict")
        except PermissionError as error:
            reasons.append(str(error))
    authors = {sub.agent for sub in plan.subtasks}
    if plan.review.agent in authors:
        reasons.append(f"revisor {plan.review.agent!r} tambem e autor; revisao precisa ser independente")

    if reasons:
        raise PlanRejected(reasons)


# --------------------------------------------------------------------------- execucao

Runner = Callable[[str, dict], Any]


def _call(agent: Any, payload: str, context: dict) -> Any:
    if hasattr(agent, "run"):
        return agent.run(payload, context)  # contrato de orchestration.AgentRole
    return agent(payload, context)


def _unpack(result: Any) -> tuple[str, tuple[str, ...]]:
    if isinstance(result, dict):
        return str(result.get("output", "")), tuple(result.get("files", ()))
    return str(result), ()


class AgentCoordinator:
    """O agente principal. Valida, distribui, faz handoff, revisa e registra.

    Mantem o objetivo original: toda subtarefa e o revisor o recebem intacto.
    """

    _claims: dict[str, str] = {}
    _claims_lock = threading.Lock()

    def __init__(self, agents: dict[str, Any], broker: ContextBroker | None = None,
                 ledger: ResultLedger | None = None, max_workers: int = 4,
                 workspace: str | Path | None = None):
        self.agents = dict(agents)
        #: Raiz onde os agentes editam. Com ela, o escopo e verificado no disco
        #: (antes x depois) e edicao fora do escopo e desfeita. Sem ela, o escopo
        #: depende do que o agente declara, e o resultado diz isso.
        self.workspace = Path(workspace).resolve() if workspace else None
        self.broker = broker or ContextBroker()
        self.ledger = ledger or ResultLedger()
        self.max_workers = max(1, max_workers)
        self.approvals: dict[tuple[str, str], str] = {}
        self.state: dict[str, dict[str, dict]] = {}

    # ---- aprovacao humana. Nao ha caminho do agente ate aqui: o agente so recebe
    # (payload, context) e nao tem referencia ao coordenador.
    def approve(self, plan: Plan, subtask_id: str, approved_by: str) -> None:
        if not approved_by.strip():
            raise ValueError("aprovacao precisa identificar o humano")
        self.approvals[(plan.task_id, subtask_id)] = approved_by
        self.ledger.record(plan.task_id, "approval_granted", subtask=subtask_id, approved_by=approved_by)

    # ---- conflito entre tarefas simultaneas NESTE processo. Nao protege contra outro
    # processo nem outra sessao (a colisao real de 28/11 foi entre sessoes): para isso,
    # cada sessao precisa de worktree propria, como manda o TEAM_PROTOCOL.
    def _claim(self, plan: Plan) -> None:
        paths = {normalize_path(p) for sub in plan.subtasks for p in sub.writes}
        with self._claims_lock:
            busy = sorted(f"{p} (tarefa {self._claims[p]})" for p in paths
                          if p in self._claims and self._claims[p] != plan.task_id)
            if busy:
                raise PlanRejected([f"arquivo ja reservado por outra tarefa: {b}" for b in busy])
            for path in paths:
                self._claims[path] = plan.task_id

    def _release(self, plan: Plan) -> None:
        with self._claims_lock:
            for path in [p for p, owner in self._claims.items() if owner == plan.task_id]:
                del self._claims[path]

    # ---- escopo verificado no disco, nao no relato do agente
    _IGNORED_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".mypy_cache"})

    def _snapshot(self) -> dict[str, bytes] | None:
        if self.workspace is None:
            return None
        ledger_path = Path(self.ledger.path).resolve() if getattr(self.ledger, "path", None) else None
        snap: dict[str, bytes] = {}
        for path in self.workspace.rglob("*"):
            if not path.is_file() or path.resolve() == ledger_path:
                continue
            rel = path.relative_to(self.workspace)
            if any(part in self._IGNORED_DIRS for part in rel.parts):
                continue
            snap[rel.as_posix()] = path.read_bytes()
        return snap

    @staticmethod
    def _changed(before: dict[str, bytes], after: dict[str, bytes]) -> dict[str, str]:
        """Caminho normalizado -> caminho real, para tudo que mudou, surgiu ou sumiu."""
        return {normalize_path(rel): rel for rel in set(before) | set(after) if before.get(rel) != after.get(rel)}

    def _restore(self, before: dict[str, bytes], rels: list[str]) -> None:
        for rel in rels:
            path = self.workspace / rel
            if rel in before:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(before[rel])
            elif path.exists():
                path.unlink()

    def _verify(self, plan: Plan, members: list[SubTask], outcomes: list, before: dict[str, bytes] | None) -> list:
        """Confere o disco depois da etapa. Fora do escopo: desfaz e falha a etapa."""
        if before is None:
            return outcomes
        changed = self._changed(before, self._snapshot() or {})
        owner = {normalize_path(p): m.id for m in members for p in m.writes}
        outside = sorted(rel for norm, rel in changed.items() if norm not in owner)
        if outside:
            self._restore(before, outside)
            self.ledger.record(plan.task_id, "scope_violation_reverted",
                               subtasks=[m.id for m in members], files=outside)
            reason = f"edicao fora do escopo declarado, desfeita: {outside}"
            if len(members) > 1:
                reason += " (lote paralelo: autoria nao atribuivel pelo disco, o lote inteiro falha)"
            return [PermissionError(reason) for _ in members]
        verified = []
        for member, outcome in zip(members, outcomes):
            if isinstance(outcome, BaseException):
                verified.append(outcome)
            else:
                mine = tuple(sorted(rel for norm, rel in changed.items() if owner.get(norm) == member.id))
                verified.append({**outcome, "files": mine})
        return verified

    def _payload(self, plan: Plan, sub: SubTask) -> str:
        return (f"Objetivo original da tarefa {plan.task_id}: {plan.objective}\n"
                f"Sua subtarefa ({sub.role}): {sub.objective}\n"
                f"Arquivos que voce pode editar: {', '.join(sub.writes) or 'nenhum'}")

    def _run_one(self, plan: Plan, sub: SubTask, handoffs: list[Handoff]) -> dict:
        agent = self.agents.get(sub.agent)
        if agent is None:
            raise LookupError(f"agente {sub.agent!r} nao registrado")
        context = {
            "task_id": plan.task_id,
            "project": plan.project,
            "objective": plan.objective,
            "subtask": sub.id,
            "role": sub.role,
            "shared": self.broker.view(plan.project, sub.context_keys),
            "handoffs": [asdict(h) for h in handoffs],
        }
        output, files = _unpack(_call(agent, self._payload(plan, sub), context))
        allowed = {normalize_path(p) for p in sub.writes}
        outside = sorted(normalize_path(f) for f in files if normalize_path(f) not in allowed)
        if outside:
            raise PermissionError(f"agente editou fora do escopo declarado: {outside}")
        return {"output": output, "files": files}

    def run(self, plan: Plan) -> dict:
        validate_plan(plan, self.broker)
        self._claim(plan)
        try:
            return self._execute(plan)
        finally:
            self._release(plan)

    def _execute(self, plan: Plan) -> dict:
        tid = plan.task_id
        by_id = {s.id: s for s in plan.subtasks}
        state = self.state.setdefault(tid, {})
        group_of = {s: g for g in plan.parallel for s in g.subtasks}
        if not any(e["event"] == "plan_accepted" for e in self.ledger.for_task(tid)):
            self.ledger.record(tid, "plan_accepted", objective=plan.objective, project=plan.project,
                               subtasks=[s.id for s in plan.subtasks],
                               parallel=[asdict(g) for g in plan.parallel])
        handoffs: list[Handoff] = []
        for sub_id, entry in state.items():
            if entry["status"] == "completed":
                for target in plan.subtasks:
                    if sub_id in target.depends_on:
                        handoffs.append(Handoff(sub_id, target.id, by_id[sub_id].agent, target.agent,
                                                entry["output"], tuple(entry["files"])))

        def status(sub_id: str) -> str:
            return state.get(sub_id, {}).get("status", "pending")

        def finish(sub: SubTask, outcome: dict | BaseException) -> None:
            if isinstance(outcome, BaseException):
                state[sub.id] = {"status": "failed", "error": f"{type(outcome).__name__}: {outcome}"}
                self.ledger.record(tid, "subtask_failed", subtask=sub.id, agent=sub.agent, error=state[sub.id]["error"])
                return
            state[sub.id] = {"status": "completed", **outcome}
            self.ledger.record(tid, "subtask_completed", subtask=sub.id, agent=sub.agent, role=sub.role,
                               output=outcome["output"], files=list(outcome["files"]))
            for target in plan.subtasks:
                if sub.id in target.depends_on:
                    handoff = Handoff(sub.id, target.id, sub.agent, target.agent, outcome["output"], tuple(outcome["files"]))
                    handoffs.append(handoff)
                    self.ledger.record(tid, "handoff", **asdict(handoff))

        def attempt(sub: SubTask) -> dict | BaseException:
            try:
                mine = [h for h in handoffs if h.to_subtask == sub.id]
                return self._run_one(plan, sub, mine)
            except Exception as error:  # falha isolada: nao derruba os outros
                return error

        while True:
            for sub in plan.subtasks:  # propaga bloqueio de dependencias que falharam
                if status(sub.id) == "pending" and any(status(d) in {"failed", "blocked"} for d in sub.depends_on):
                    state[sub.id] = {"status": "blocked"}
                    self.ledger.record(tid, "subtask_blocked", subtask=sub.id, reason="dependencia falhou")
            ready = [s for s in plan.subtasks if status(s.id) == "pending"
                     and all(status(d) == "completed" for d in s.depends_on)]
            runnable = []
            for sub in ready:
                if sub.requires_approval and (tid, sub.id) not in self.approvals:
                    state[sub.id] = {"status": "awaiting_approval"}
                    self.ledger.record(tid, "approval_requested", subtask=sub.id, agent=sub.agent)
                else:
                    runnable.append(sub)
            if not runnable:
                break
            ready_ids = {s.id for s in runnable}
            batch = next((list(g.subtasks) for g in plan.parallel
                          if all(s in ready_ids for s in g.subtasks)), None)
            if batch is not None:
                members = [by_id[s] for s in batch]
                self.ledger.record(tid, "parallel_started", subtasks=batch, gain=group_of[batch[0]].gain,
                                   justification=group_of[batch[0]].justification)
                before = self._snapshot()
                with ThreadPoolExecutor(max_workers=min(self.max_workers, len(members))) as pool:
                    outcomes = list(pool.map(attempt, members))
                outcomes = self._verify(plan, members, outcomes, before)
                for sub, outcome in zip(members, outcomes):
                    finish(sub, outcome)
            else:
                sub = runnable[0]  # padrao: sequencial
                before = self._snapshot()
                (outcome,) = self._verify(plan, [sub], [attempt(sub)], before)
                finish(sub, outcome)

        # Pendentes de aprovacao voltam a "pending" para a proxima chamada de run().
        waiting = [s for s, e in state.items() if e["status"] == "awaiting_approval"]
        for sub_id in waiting:
            state[sub_id] = {"status": "pending"}
        failed = [s for s, e in state.items() if e["status"] in {"failed", "blocked"}]
        result = {"task_id": tid, "objective": plan.objective, "project": plan.project,
                  "subtasks": copy.deepcopy(state), "handoffs": [asdict(h) for h in handoffs],
                  "awaiting_approval": waiting, "review": None,
                  # Falso: o escopo veio do relato dos agentes, sem conferencia no disco.
                  "scope_verified": self.workspace is not None}
        if waiting:
            result["status"] = "awaiting_approval"
        elif failed:
            result["status"] = "failed"
        else:
            result["review"] = self._review(plan, state)
            result["status"] = {"accept": "completed", "reject": "review_rejected"}.get(
                result["review"]["verdict"], "review_inconclusive")
        self.ledger.record(tid, "task_finished", status=result["status"], failed=failed, awaiting_approval=waiting)
        return result

    def _review(self, plan: Plan, state: dict[str, dict]) -> dict:
        reviewer = self.agents.get(plan.review.agent)
        bundle = {s: {"output": e["output"], "files": list(e["files"])} for s, e in state.items()}
        if reviewer is None:
            review = {"verdict": "inconclusive", "notes": f"revisor {plan.review.agent!r} nao registrado"}
        else:
            context = {"task_id": plan.task_id, "project": plan.project, "objective": plan.objective,
                       "role": "reviewer", "deliveries": copy.deepcopy(bundle)}
            payload = (f"Revise contra o objetivo original: {plan.objective}\n"
                       "Responda {'verdict': 'accept'|'reject', 'notes': ...}.")
            try:
                raw = _call(reviewer, payload, context)
                verdict = str(raw.get("verdict", "")) if isinstance(raw, dict) else ""
                notes = raw.get("notes", "") if isinstance(raw, dict) else str(raw)
                review = {"verdict": verdict if verdict in {"accept", "reject"} else "inconclusive", "notes": notes}
            except Exception as error:
                review = {"verdict": "inconclusive", "notes": f"revisor falhou: {type(error).__name__}: {error}"}
        review["reviewer"] = plan.review.agent
        self.ledger.record(plan.task_id, "review", **review)
        return review
