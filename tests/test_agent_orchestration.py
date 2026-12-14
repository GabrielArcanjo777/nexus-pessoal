import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.agent_orchestration import (
    AgentCoordinator, ContextBroker, ParallelGroup, Plan, PlanRejected, ResultLedger,
    ReviewStep, SubTask, validate_plan,
)
from agent.agents import HUMAN_ONLY, ROLES
from agent.orchestration import AgentRole as ProviderAgent
from agent.runtime import MockModel

GOOD_REASON = "modulos independentes; dois revisores pegam erros diferentes e o tempo cai pela metade"


def accept(payload, context):
    return {"verdict": "accept", "notes": "ok"}


def echo(name):
    def run(payload, context):
        return {"output": f"{name} feito", "files": []}
    return run


def plan(subtasks, parallel=(), project="nexus", task_id="T1", reviewer="rev"):
    return Plan(task_id=task_id, objective="Entregar o modulo X com testes", project=project,
                subtasks=tuple(subtasks), review=ReviewStep(agent=reviewer), parallel=tuple(parallel))


class ConflictTests(unittest.TestCase):
    def test_same_file_two_agents_refused_before_execution(self):
        calls = []

        def spy(payload, context):
            calls.append(context["subtask"])
            return "x"

        p = plan([SubTask("a", "dev1", "executor", "edita", "nexus", writes=("agent/x.py",)),
                  SubTask("b", "doc1", "documenter", "edita", "nexus", writes=("AGENT\\X.py",))])
        coord = AgentCoordinator({"dev1": spy, "doc1": spy, "rev": accept})
        with self.assertRaises(PlanRejected) as caught:
            coord.run(p)
        self.assertTrue(any("conflito de arquivo" in r for r in caught.exception.reasons))
        self.assertEqual(calls, [])
        self.assertEqual(coord.ledger.events, [])

    def test_concurrent_task_with_reserved_file_refused(self):
        started, release = threading.Event(), threading.Event()

        def slow(payload, context):
            started.set()
            release.wait(5)
            return "ok"

        first = plan([SubTask("a", "dev1", "executor", "edita", "nexus", writes=("agent/shared.py",))], task_id="TA")
        second = plan([SubTask("b", "dev2", "executor", "edita", "nexus", writes=("agent/shared.py",))], task_id="TB")
        coord = AgentCoordinator({"dev1": slow, "dev2": echo("dev2"), "rev": accept})
        worker = threading.Thread(target=coord.run, args=(first,))
        worker.start()
        self.assertTrue(started.wait(5))
        try:
            with self.assertRaises(PlanRejected) as caught:
                coord.run(second)
            self.assertIn("reservado por outra tarefa", str(caught.exception))
        finally:
            release.set()
            worker.join(5)
        self.assertEqual(coord.run(second)["status"], "completed")  # reserva liberada

    def test_write_by_non_writer_role_and_out_of_scope_write(self):
        with self.assertRaises(PlanRejected):
            validate_plan(plan([SubTask("a", "pl", "planner", "planeja", "nexus", writes=("x.py",))]))
        sneaky = lambda payload, context: {"output": "ok", "files": ["outro.py"]}
        p = plan([SubTask("a", "dev1", "executor", "edita", "nexus", writes=("x.py",))])
        result = AgentCoordinator({"dev1": sneaky, "rev": accept}).run(p)
        self.assertEqual(result["subtasks"]["a"]["status"], "failed")
        self.assertIn("fora do escopo", result["subtasks"]["a"]["error"])


class ParallelTests(unittest.TestCase):
    def test_parallel_without_justification_refused(self):
        subs = [SubTask("a", "dev1", "executor", "a", "nexus"), SubTask("b", "dev2", "executor", "b", "nexus")]
        for group in (ParallelGroup(("a", "b"), "speed", ""),
                      ParallelGroup(("a", "b"), "speed", "porque sim"),
                      ParallelGroup(("a", "b"), "parecer sofisticado", GOOD_REASON)):
            with self.assertRaises(PlanRejected):
                validate_plan(plan(subs, [group]))
        validate_plan(plan(subs, [ParallelGroup(("a", "b"), "speed", GOOD_REASON)]))

    def test_dependent_tasks_cannot_be_parallel(self):
        subs = [SubTask("a", "dev1", "executor", "a", "nexus"),
                SubTask("m", "dev3", "executor", "m", "nexus", depends_on=("a",)),
                SubTask("b", "dev2", "executor", "b", "nexus", depends_on=("m",))]
        with self.assertRaises(PlanRejected) as caught:
            validate_plan(plan(subs, [ParallelGroup(("a", "b"), "speed", GOOD_REASON)]))
        self.assertTrue(any("nao rodam em paralelo" in r for r in caught.exception.reasons))

    def test_sequential_by_default_and_parallel_only_when_justified(self):
        active, peak, lock = [0], [0], threading.Lock()

        def tracked(payload, context):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return "ok"

        subs = [SubTask("a", "dev1", "executor", "a", "nexus"), SubTask("b", "dev2", "executor", "b", "nexus")]
        agents = {"dev1": tracked, "dev2": tracked, "rev": accept}
        AgentCoordinator(agents).run(plan(subs, task_id="S"))
        self.assertEqual(peak[0], 1)
        peak[0] = 0
        AgentCoordinator(agents).run(plan(subs, [ParallelGroup(("a", "b"), "speed", GOOD_REASON)], task_id="P"))
        self.assertEqual(peak[0], 2)


class PermissionTests(unittest.TestCase):
    def test_human_only_refused_for_every_role(self):
        for role in ROLES:
            for operation in sorted(HUMAN_ONLY):
                with self.subTest(role=role, operation=operation):
                    p = plan([SubTask("a", "ag", role, "faz", "nexus", operations=(operation,))])
                    with self.assertRaises(PlanRejected) as caught:
                        validate_plan(p)
                    self.assertIn("HUMAN_ONLY", str(caught.exception))

    def test_reviewer_must_be_independent(self):
        with self.assertRaises(PlanRejected):
            validate_plan(plan([SubTask("a", "rev", "executor", "faz", "nexus")]))

    def test_approval_point_pauses_until_human_approves(self):
        subs = [SubTask("a", "dev1", "executor", "prepara", "nexus"),
                SubTask("b", "dev2", "executor", "aplica", "nexus", depends_on=("a",), requires_approval=True)]
        p = plan(subs)
        calls = []
        agents = {"dev1": echo("a"), "dev2": lambda pl, ctx: calls.append(ctx["handoffs"]) or "b feito", "rev": accept}
        coord = AgentCoordinator(agents)
        first = coord.run(p)
        self.assertEqual(first["status"], "awaiting_approval")
        self.assertEqual(calls, [])
        coord.approve(p, "b", approved_by="revisor")
        second = coord.run(p)
        self.assertEqual(second["status"], "completed")
        self.assertEqual(calls[0][0]["from_subtask"], "a")  # handoff chegou
        self.assertEqual(calls[0][0]["output"], "a feito")


class FailureAndLedgerTests(unittest.TestCase):
    def test_failure_preserves_other_results_and_ledger(self):
        def boom(payload, context):
            raise RuntimeError("quebrou")

        subs = [SubTask("a", "dev1", "executor", "a", "nexus", writes=("a.py",)),
                SubTask("b", "dev2", "executor", "b", "nexus", writes=("b.py",)),
                SubTask("c", "dev3", "executor", "c", "nexus", depends_on=("b",)),
                SubTask("d", "doc", "documenter", "d", "nexus")]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            coord = AgentCoordinator({"dev1": echo("a"), "dev2": boom, "dev3": echo("c"), "doc": echo("d"), "rev": accept},
                                     ledger=ResultLedger(path))
            result = coord.run(plan(subs, [ParallelGroup(("a", "b"), "speed", GOOD_REASON)]))
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["subtasks"]["a"], {"status": "completed", "output": "a feito", "files": ()})
        self.assertEqual(result["subtasks"]["b"]["status"], "failed")
        self.assertEqual(result["subtasks"]["c"]["status"], "blocked")
        self.assertEqual(result["subtasks"]["d"]["status"], "completed")
        events = [e["event"] for e in lines]
        self.assertEqual(events[0], "plan_accepted")
        self.assertEqual(events[-1], "task_finished")
        self.assertIn("subtask_failed", events)
        self.assertEqual(len(lines), len(coord.ledger.events))

    def test_reuses_existing_provider_agent_and_review(self):
        worker = ProviderAgent("executor", MockModel(), "Execute.")
        p = plan([SubTask("a", "dev1", "executor", "faz", "nexus")])
        result = AgentCoordinator({"dev1": worker, "rev": lambda pl, ctx: {"verdict": "reject", "notes": "falta teste"}}).run(p)
        self.assertTrue(result["subtasks"]["a"]["output"].startswith("MOCK_OK"))
        self.assertIn("Entregar o modulo X", result["subtasks"]["a"]["output"])  # objetivo original repassado
        self.assertEqual(result["status"], "review_rejected")


class ContextIsolationTests(unittest.TestCase):
    def test_context_does_not_leak_between_projects(self):
        broker = ContextBroker()
        broker.put("alpha", "segredo", "dado do alpha")
        broker.put("beta", "notas", "dado do beta")
        seen = []
        spy = lambda payload, ctx: seen.append(ctx["shared"]) or "ok"
        coord = AgentCoordinator({"dev1": spy, "rev": accept}, broker=broker)

        leak = plan([SubTask("a", "dev1", "executor", "a", "beta", context_keys=("segredo",))], project="beta", task_id="L")
        with self.assertRaises(PlanRejected):
            coord.run(leak)
        cross = plan([SubTask("a", "dev1", "executor", "a", "alpha", context_keys=("segredo",))], project="beta", task_id="X")
        with self.assertRaises(PlanRejected):
            coord.run(cross)
        self.assertEqual(seen, [])

        ok = plan([SubTask("a", "dev1", "executor", "a", "beta", context_keys=("notas",))], project="beta", task_id="OK")
        coord.run(ok)
        self.assertEqual(seen, [{"notas": "dado do beta"}])
        seen[0]["notas"] = "alterado pelo agente"
        self.assertEqual(broker.view("beta", ("notas",)), {"notas": "dado do beta"})  # copia, nao referencia


if __name__ == "__main__":
    unittest.main()
