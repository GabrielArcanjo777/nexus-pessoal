import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class McpCliTests(unittest.TestCase):
    def test_mcp_serve_starts_stdio_server_from_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "test-agent"}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cf_list_projects", "arguments": {}}},
            ]
            result = subprocess.run(
                [sys.executable, "-m", "agent", "mcp-serve", "--workspace", directory],
                input="\n".join(json.dumps(message) for message in messages) + "\n",
                capture_output=True,
                text=True,
                cwd=Path(__file__).resolve().parents[1],
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            responses = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([response["id"] for response in responses], [1, 2, 3])
            self.assertIn("cf_compile_context", [tool["name"] for tool in responses[1]["result"]["tools"]])
            self.assertFalse(responses[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
