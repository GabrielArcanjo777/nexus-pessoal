import tempfile
import unittest
from pathlib import Path

from agent.graph import build_graph, render_html
from agent.storage import Storage


class KnowledgeGraphTests(unittest.TestCase):
    def test_static_relationships_are_not_rendered_as_live_activity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            storage = Storage(root / "agent.db", root / "events.jsonl")
            try:
                graph = build_graph(storage)
                html = render_html(graph)
                self.assertEqual(graph["stats"]["active_flows"], 0)
                self.assertIn("nenhum fluxo operacional reportado", html)
                self.assertNotIn("f.p=(f.p+f.v)%1", html)
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()
