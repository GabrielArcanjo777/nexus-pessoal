import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.cli import main


class DashboardCliConfigurationTests(unittest.TestCase):
    def test_serve_passes_the_explicit_vault_to_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            vault = root / "vault"
            workspace.mkdir()
            vault.mkdir()

            with patch("agent.dashboard.serve") as dashboard_serve:
                with contextlib.redirect_stdout(io.StringIO()):
                    result = main([
                        "serve", "--workspace", str(workspace),
                        "--vault", str(vault), "--port", "8767",
                    ])

            self.assertEqual(result, 0)
            dashboard_serve.assert_called_once()
            storage = dashboard_serve.call_args.args[0]
            self.assertEqual(storage.db_path, workspace / ".ai-agent" / "agent.db")
            self.assertEqual(dashboard_serve.call_args.kwargs["port"], 8767)
            self.assertEqual(dashboard_serve.call_args.kwargs["vault"], vault)


if __name__ == "__main__":
    unittest.main()
