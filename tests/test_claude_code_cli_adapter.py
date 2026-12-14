"""Claude Code CLI provider tests; subprocesses are mocked, no real model call."""
import json
import subprocess
import unittest
from unittest.mock import patch

from agent.adapters import ClaudeCodeCLIProvider
from agent.gateway import ConnectionState, ProviderTimeout


class Completed:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


class ClaudeCodeCLIProviderTests(unittest.TestCase):
    def provider(self, **kwargs):
        return ClaudeCodeCLIProvider(executable="claude-test", **kwargs)

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run", return_value=Completed(
        stdout=json.dumps({"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"})
    ))
    def test_not_logged_in_is_reported_without_model_request(self, run, which):
        provider = self.provider()
        status = provider.availability()
        self.assertFalse(status.available)
        self.assertEqual(status.resolved_state(), ConnectionState.NOT_CONFIGURED)
        self.assertIn("claude auth login", status.reason)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["C:/tools/claude.exe", "auth", "status", "--json"])

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run", return_value=Completed(
        stdout=json.dumps({"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"})
    ))
    def test_subscription_oauth_is_available_without_api_key(self, run, which):
        status = self.provider().availability()
        self.assertTrue(status.available)
        self.assertIn("assinatura", status.reason.lower())

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run", return_value=Completed(
        stdout=json.dumps({"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"})
    ))
    def test_status_check_is_cached_and_uses_a_short_deadline(self, run, which):
        provider = self.provider()
        first = provider.availability()
        second = provider.availability()
        self.assertTrue(first.available)
        self.assertIs(first, second)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], 2.0)

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run", return_value=Completed(
        stdout=json.dumps({"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"})
    ))
    def test_api_key_auth_is_not_accepted_as_subscription_connector(self, run, which):
        status = self.provider().availability()
        self.assertFalse(status.available)
        self.assertIn("assinatura", status.reason.lower())

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run")
    def test_send_uses_print_json_no_tools_and_strips_api_billing_env(self, run, which):
        run.side_effect = [
            Completed(stdout=json.dumps({"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"})),
            Completed(stdout=json.dumps({
                "type": "result", "subtype": "success", "result": "Resposta via assinatura",
                "model": "claude-test", "usage": {"input_tokens": 30, "output_tokens": 12},
                "session_id": "session-test"
            })),
        ]
        provider = self.provider()
        with patch.dict("os.environ", {
            "ANTHROPIC_API_KEY": "must-not-be-used",
            "ANTHROPIC_AUTH_TOKEN": "must-not-be-used-either",
            "KEEP_ME": "yes",
        }, clear=False):
            result = provider.send("Pedido NEXUS", {"project": "demo"})
        command = run.call_args_list[1].args[0]
        self.assertEqual(command[:2], ["C:/tools/claude.exe", "-p"])
        self.assertIn("--output-format", command)
        self.assertIn("json", command)
        self.assertIn("--tools", command)
        self.assertIn("", command)
        self.assertIn("--no-session-persistence", command)
        self.assertEqual(run.call_args_list[1].kwargs["input"], "Pedido NEXUS")
        env = run.call_args_list[1].kwargs["env"]
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertEqual(env["KEEP_ME"], "yes")
        self.assertEqual(result["text"], "Resposta via assinatura")
        self.assertEqual(result["model"], "claude-test")
        self.assertEqual(result["usage"]["input_tokens"], 30)
        self.assertEqual(result["provider_session_id"], "session-test")

    @patch("shutil.which", return_value="C:/tools/claude.exe")
    @patch("subprocess.run")
    def test_timeout_is_typed_and_does_not_retry(self, run, which):
        run.side_effect = [
            Completed(stdout=json.dumps({"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"})),
            subprocess.TimeoutExpired(["claude"], 60),
        ]
        with self.assertRaises(ProviderTimeout):
            self.provider(timeout=60).send("Pedido", {})
        self.assertEqual(run.call_count, 2)

    @patch("shutil.which", return_value=None)
    @patch("subprocess.run")
    def test_missing_cli_is_not_configured_and_never_spawns(self, run, which):
        status = self.provider().availability()
        self.assertFalse(status.available)
        self.assertIn("Claude Code CLI", status.reason)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
