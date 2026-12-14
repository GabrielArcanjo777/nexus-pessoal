import tempfile
import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent.context import ContextCompiler
from agent.analyzer import PythonAnalyzer
from agent.config import Settings
from agent.delta import DeltaWriter
from agent.costs import CostRouter, ModelOption
from agent.dashboard import HTML, handler
from agent.evaluation import Evaluator
from agent.governance import PermissionPolicy, Redactor
from agent.indexing import MultiLanguageIndexer
from agent.integrations import OAuthPKCE, RestClient
from agent.memory_policy import MemoryPolicy
from agent.orchestration import AgentRole, MultiAgentPipeline, PersistentJobQueue, WorkerPool
from agent.retrieval import HashEmbedding, OptionalSemanticIndex
from agent.runtime import FileCache, MockModel, Orchestrator, RuleRouter
from agent.state import StateEngine
from agent.storage import Storage
from agent.tools import LocalTools
from agent.verifier import DeterministicVerifier
from agent.cli import advanced_demo


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.storage = Storage(self.root / "agent.db", self.root / "events.jsonl")
        self.state = StateEngine(self.storage)

    def tearDown(self):
        self.storage.close()
        self.temp.cleanup()

    def test_entities_events_and_reconstruction(self):
        task = self.state.create("task", "Teste")
        self.state.complete_task(task.id)
        self.assertEqual(self.storage.get(task.id).status, "completed")
        self.assertEqual(self.storage.reconstruct()[task.id]["status"], "completed")
        self.assertEqual([x["event"] for x in self.storage.events()], ["task_created", "task_completed"])

    def test_relations_checkpoint_and_handoff(self):
        task = self.state.create("task", "Implementar", status="in_progress")
        decision = self.state.create("decision", "SQLite")
        self.state.relate(task.id, decision.id)
        checkpoint = self.state.checkpoint("Agente", task.id, "Testar")
        self.assertIn(decision.id, self.storage.get(task.id).relations)
        self.assertIn("NEXT: Testar", self.state.handoff(checkpoint.id))

    def test_context_budget_prioritizes_related(self):
        related = self.state.create("decision", "Relevante", "x" * 40)
        self.state.create("fact", "Irrelevante", "y" * 1000, scope="other")
        task = self.state.create("task", "Atual", relations=[related.id], scope="core")
        package = ContextCompiler(self.storage).compile(task.id, "Meta", max_tokens=350)
        self.assertEqual(package.relevant_decisions[0]["id"], related.id)
        self.assertLessEqual(package.token_estimate, 350)
        self.assertTrue(package.omitted_ids)

    def test_router_and_orchestrator(self):
        task = self.state.create("task", "Executar")
        runtime = Orchestrator(self.storage, self.root, MockModel())
        self.assertEqual(RuleRouter().route("listar tarefas").target, "deterministic")
        self.assertEqual(runtime.run("Pense em uma solução", task.id, "Meta")["route"]["target"], "model")

    def test_cache_invalidates_by_hash(self):
        path = self.root / "a.txt"
        path.write_text("a")
        tools = LocalTools(self.root)
        cache = FileCache(self.storage, tools)
        key = cache.put("consulta", "resultado", ["a.txt"])
        self.assertEqual(cache.get(key), "resultado")
        path.write_text("b")
        self.assertIsNone(cache.get(key))

    def test_rebuild_database_from_events(self):
        task = self.state.create("task", "Reconstruir")
        self.storage.connection.execute("DELETE FROM entities")
        self.assertIsNone(self.storage.get(task.id))
        self.assertGreaterEqual(self.storage.rebuild_database(), 1)
        self.assertEqual(self.storage.get(task.id).title, "Reconstruir")

    def test_delta_writer(self):
        writer = DeltaWriter(self.storage)
        writer.write(additions=["TASK-001"], next_action="Continuar")
        self.assertEqual(writer.since()[0]["payload"]["next"], "Continuar")

    def test_python_analyzer_and_verifier(self):
        source = self.root / "sample.py"
        source.write_text("import json\n\nclass A:\n    def run(self):\n        return 1\n")
        analysis = PythonAnalyzer().analyze(source)
        self.assertEqual([x["name"] for x in analysis["symbols"]], ["A", "run"])
        verified = DeterministicVerifier(self.root).run(["python", "-m", "py_compile", "sample.py"])
        self.assertTrue(verified.passed)

    def test_settings_validation(self):
        config = self.root / "config.json"
        config.write_text('{"max_context_tokens": 1000, "reserved_output_tokens": 100}')
        self.assertEqual(Settings.load(config).max_context_tokens, 1000)

    def test_multilanguage_indexer(self):
        java = self.root / "Book.java"
        java.write_text("class Book { public String title() { return \"x\"; } }")
        result = MultiLanguageIndexer().analyze(java)
        self.assertIn("Book", [symbol["name"] for symbol in result["symbols"]])

    def test_oauth_pkce_and_external_write_guard(self):
        pkce = OAuthPKCE.challenge()
        url = OAuthPKCE.authorization_url("https://example.test/auth", "client", "http://localhost/callback", ["repo"], pkce)
        self.assertIn("code_challenge_method=S256", url)
        with self.assertRaises(PermissionError):
            RestClient("https://example.test").request("POST", "/items", {})

    def test_cost_router_and_memory_policy(self):
        options = [ModelOption("cheap", {"text"}, 1, 2), ModelOption("strong", {"text", "coding"}, 5, 10, priority=1)]
        self.assertEqual(CostRouter().choose(options, "coding", 1000, 500, 1).name, "strong")
        task = self.state.create("task", "Hot", status="in_progress")
        self.assertEqual(MemoryPolicy().classify(task), "hot")

    def test_job_queue_idempotency_and_worker(self):
        queue = PersistentJobQueue(self.root / "queue.db")
        first = queue.enqueue("TASK-001", {"value": 2})
        second = queue.enqueue("TASK-001", {"value": 2})
        self.assertEqual(first, second)
        WorkerPool(queue, lambda payload: {"result": payload["value"] * 2}).drain()
        self.assertEqual(queue.get(first)["status"], "completed")
        queue.close()

    def test_multiagent_pipeline(self):
        roles = [AgentRole(name, MockModel(), name) for name in ("planner", "executor", "verifier", "memory_writer")]
        output = MultiAgentPipeline(*roles).run("request", {})
        self.assertEqual(set(output), {"planner", "executor", "verifier", "memory_writer"})

    def test_optional_embeddings_governance_and_eval(self):
        index = OptionalSemanticIndex(HashEmbedding())
        index.add("A", "sqlite persistent memory")
        index.add("B", "banana recipe")
        self.assertEqual(index.search("sqlite memory")[0][0], "A")
        with self.assertRaises(PermissionError):
            PermissionPolicy().authorize("deploy")
        self.assertIn("[REDACTED]", Redactor().redact("api_key=secret-value"))
        self.assertTrue(Evaluator().run("ok", lambda: 1).passed)
        self.assertIn("/api/state", HTML)

    def test_advanced_demo(self):
        result = advanced_demo(self.root / "advanced")
        self.assertEqual(result["job"], "completed")
        self.assertTrue(all(item["passed"] for item in result["evaluations"]))

    def test_dashboard_serves_state_across_thread(self):
        self.state.create("task", "Dashboard")
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.storage))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/state") as response:
                data = json.load(response)
            self.assertEqual(data["entities"][0]["title"], "Dashboard")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
