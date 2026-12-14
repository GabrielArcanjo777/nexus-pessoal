"""Conectores da Central de Integrações: protocolo, limites e tratamento de erro.

Nenhum teste sai da máquina: o transporte recebe um `urlopen` falso que devolve
respostas fixas. As credenciais são fictícias e nunca devem aparecer em erro,
log ou mensagem.
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from agent.integration_connectors import (
    AnthropicConnector,
    ConnectorError,
    ExportConnector,
    GeminiConnector,
    GitHubConnector,
    HttpTransport,
    LocalStorageConnector,
    OpenAIConnector,
    default_connectors,
)

CHAVE = "sk-ficticio-NAO-PODE-VAZAR-1234567890"
TOKEN_GITHUB = "ghp_ficticio_NAO_PODE_VAZAR_1234567890"


class FakeResponse:
    def __init__(self, payload, *, url=None,
                 status=200, headers=None):
        self._raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
        self._url = url
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, size=-1):
        if size is None or size < 0:
            return self._raw
        return self._raw[:size]

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUrlopen:
    """Registra cada chamada e devolve a resposta configurada."""

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def __call__(self, request, timeout=None):
        self.calls.append({
            "url": request.full_url, "method": request.get_method(),
            "headers": {key.lower(): value
                        for key, value in request.header_items()},
            "timeout": timeout,
        })
        if self.error is not None:
            raise self.error
        if self.response is not None and getattr(self.response, "_url", None) is None:
            # Sem redirecionamento configurado, a resposta vem da própria URL.
            try:
                self.response._url = request.full_url
            except AttributeError:
                pass
        return self.response


def transporte(response=None, error=None, **kwargs):
    return HttpTransport(urlopen=FakeUrlopen(response, error), **kwargs)


class TransportTests(unittest.TestCase):
    def test_envia_json_com_usuario_agent_e_sem_redirect(self):
        fake = FakeUrlopen(FakeResponse({"ok": True}))
        transport = HttpTransport(urlopen=fake)
        result = transport.request("POST", "https://api.example.test/v1/x",
                                   payload={"a": 1}, secret=CHAVE)
        self.assertEqual(result.data, {"ok": True})
        chamada = fake.calls[0]
        self.assertEqual(chamada["method"], "POST")
        self.assertEqual(chamada["headers"]["content-type"], "application/json")
        self.assertIn("nexus-integration-center", chamada["headers"]["user-agent"])
        self.assertNotIn(CHAVE, json.dumps(chamada["headers"]))

    def test_redirect_para_outra_origem_e_recusado(self):
        fake = FakeUrlopen(FakeResponse({"ok": True}, url="https://evil.test/roubou"))
        transport = HttpTransport(urlopen=fake)
        with self.assertRaises(ConnectorError) as ctx:
            transport.request("GET", "https://api.example.test/v1/models", secret=CHAVE)
        self.assertEqual(ctx.exception.error_type, "redirect_refused")

    def test_resposta_gigante_e_recusada(self):
        grande = {"data": ["x" * 1000]}
        transport = HttpTransport(urlopen=FakeUrlopen(FakeResponse(grande)),
                                  max_response_bytes=100)
        with self.assertRaises(ConnectorError) as ctx:
            transport.request("GET", "https://api.example.test/v1/models", secret=CHAVE)
        self.assertEqual(ctx.exception.error_type, "response_too_large")

    def test_401_429_e_500_mapeados_sem_ecolhar_a_credencial(self):
        for status, esperado in ((401, "invalid_credential"), (403, "invalid_credential"),
                                 (429, "rate_limited"), (500, "http_error")):
            erro = urllib.error.HTTPError(
                "https://api.example.test/v1", status, "erro", {"Retry-After": "7"},
                io.BytesIO(json.dumps({"error": f"falha com {CHAVE}"}).encode()))
            transport = HttpTransport(urlopen=FakeUrlopen(error=erro))
            with self.assertRaises(ConnectorError) as ctx:
                transport.request("GET", "https://api.example.test/v1", secret=CHAVE)
            self.assertEqual(ctx.exception.error_type, esperado, status)
            self.assertEqual(ctx.exception.status, status)
            self.assertNotIn(CHAVE, str(ctx.exception))
            if status == 429:
                self.assertEqual(ctx.exception.retry_after, 7.0)

    def test_corpo_invalido_vira_interface_changed(self):
        class Ruim:
            status = 200
            headers = {}
            def read(self, size=-1): return b"nao-e-json"
            def geturl(self): return "https://api.example.test/x"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        transport = HttpTransport(urlopen=FakeUrlopen(Ruim()))
        with self.assertRaises(ConnectorError) as ctx:
            transport.request("GET", "https://api.example.test/x", secret=CHAVE)
        self.assertEqual(ctx.exception.error_type, "interface_changed")

    def test_erro_de_rede_com_a_credencial_e_redigido(self):
        erro = urllib.error.URLError(f"falha ao conectar com {CHAVE}")
        transport = HttpTransport(urlopen=FakeUrlopen(error=erro))
        with self.assertRaises(ConnectorError) as ctx:
            transport.request("GET", "https://api.example.test/x", secret=CHAVE)
        self.assertEqual(ctx.exception.error_type, "network_error")
        self.assertNotIn(CHAVE, str(ctx.exception))


class OpenAIConnectorTests(unittest.TestCase):
    def setUp(self):
        self.config = {"default_model": "gpt-teste"}

    def test_manifesto_declara_leitura_e_escrita(self):
        manifest = OpenAIConnector().manifest
        self.assertIn("list_models", manifest.read_operations)
        self.assertIn("complete", manifest.write_operations)
        self.assertIn("inteligência artificial", manifest.category)

    def test_list_models_devolve_ids_e_dono(self):
        fake = FakeUrlopen(FakeResponse({"data": [{"id": "gpt-teste", "owned_by": "openai"}]}))
        connector = OpenAIConnector(transport=HttpTransport(urlopen=fake))
        models = connector.models(self.config, CHAVE)
        self.assertEqual(models, [{"id": "gpt-teste", "owned_by": "openai"}])
        self.assertEqual(fake.calls[0]["headers"]["authorization"], f"Bearer {CHAVE}")

    def test_complete_usa_a_resposta_e_retorna_usage(self):
        payload = {"model": "gpt-teste", "output": [
            {"content": [{"type": "output_text", "text": "resposta ok"}]}],
            "usage": {"input_tokens": 12, "output_tokens": 4}}
        fake = FakeUrlopen(FakeResponse(payload, url="https://api.openai.com/v1/responses"))
        connector = OpenAIConnector(transport=HttpTransport(urlopen=fake))
        result = connector.execute("complete", self.config, CHAVE, {"prompt": "oi"})
        self.assertEqual(result.data["text"], "resposta ok")
        self.assertEqual(result.usage["input_tokens"], 12)
        self.assertTrue(fake.calls[0]["url"].endswith("/responses"))

    def test_endpoint_compativel_usa_chat_completions(self):
        payload = {"model": "llama", "choices": [{"message": {"content": "ok"}}],
                   "usage": {"prompt_tokens": 3, "completion_tokens": 2}}
        fake = FakeUrlopen(FakeResponse(payload))
        connector = OpenAIConnector(transport=HttpTransport(urlopen=fake), compatible=True)
        result = connector.execute("complete", {"default_model": "llama",
                                                "base_url": "http://127.0.0.1:11434/v1",
                                                "allow_insecure_localhost": True},
                                   CHAVE, {"prompt": "oi"})
        self.assertEqual(result.data["text"], "ok")
        self.assertTrue(fake.calls[0]["url"].endswith("/chat/completions"))

    def test_base_url_insegura_e_recusada(self):
        connector = OpenAIConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.models({"base_url": "http://api.example.test/v1"}, CHAVE)
        self.assertEqual(ctx.exception.error_type, "configuration_incomplete")

    def test_sem_credencial_e_configuration_incomplete(self):
        connector = OpenAIConnector()
        with self.assertRaises(ConnectorError) as ctx:
            connector.test(self.config, None)
        self.assertEqual(ctx.exception.error_type, "configuration_incomplete")

    def test_modelo_ausente_e_configuration_incomplete(self):
        connector = OpenAIConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("complete", {}, CHAVE, {"prompt": "oi"})
        self.assertEqual(ctx.exception.error_type, "configuration_incomplete")

    def test_prompt_ausente_e_invalid_input(self):
        connector = OpenAIConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("complete", self.config, CHAVE, {})
        self.assertEqual(ctx.exception.error_type, "invalid_input")


class AnthropicConnectorTests(unittest.TestCase):
    def test_cabecalhos_versao_e_chave(self):
        fake = FakeUrlopen(FakeResponse({"content": [{"type": "text", "text": "olá"}],
                                         "model": "claude-teste",
                                         "usage": {"input_tokens": 5, "output_tokens": 2}}))
        connector = AnthropicConnector(transport=HttpTransport(urlopen=fake))
        result = connector.execute("complete", {"default_model": "claude-teste"}, CHAVE,
                                   {"prompt": "oi"})
        headers = fake.calls[0]["headers"]
        self.assertEqual(headers["x-api-key"], CHAVE)
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertEqual(result.data["text"], "olá")

    def test_resposta_sem_texto_e_interface_changed(self):
        fake = FakeUrlopen(FakeResponse({"content": [{"type": "thinking", "text": ""}]}))
        connector = AnthropicConnector(transport=HttpTransport(urlopen=fake))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("complete", {"default_model": "claude-teste"}, CHAVE,
                              {"prompt": "oi"})
        self.assertEqual(ctx.exception.error_type, "interface_changed")


class GeminiConnectorTests(unittest.TestCase):
    def test_chave_no_cabecalho_e_extraido_dos_candidates(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "resposta gemini"}]}}],
                   "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3}}
        fake = FakeUrlopen(FakeResponse(payload))
        connector = GeminiConnector(transport=HttpTransport(urlopen=fake))
        result = connector.execute("complete", {"default_model": "gemini-teste"}, CHAVE,
                                   {"prompt": "oi"})
        self.assertEqual(result.data["text"], "resposta gemini")
        self.assertEqual(fake.calls[0]["headers"]["x-goog-api-key"], CHAVE)
        self.assertIn("models/gemini-teste:generateContent", fake.calls[0]["url"])

    def test_resposta_bloqueada_e_empty_or_blocked_response(self):
        fake = FakeUrlopen(FakeResponse({"promptFeedback": {"blockReason": "SAFETY"}}))
        connector = GeminiConnector(transport=HttpTransport(urlopen=fake))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("complete", {"default_model": "gemini-teste"}, CHAVE,
                              {"prompt": "oi"})
        self.assertEqual(ctx.exception.error_type, "empty_or_blocked_response")


class GitHubConnectorTests(unittest.TestCase):
    def test_teste_devolve_conta_e_escopos(self):
        fake = FakeUrlopen(FakeResponse(
            {"login": "usuario-teste", "id": 42},
            headers={"x-oauth-scopes": "repo, read:org",
                     "x-ratelimit-remaining": "4999"}))
        connector = GitHubConnector(transport=HttpTransport(urlopen=fake))
        result = connector.test({}, TOKEN_GITHUB)
        self.assertTrue(result["ok"])
        self.assertEqual(result["account"], "usuario-teste")
        self.assertEqual(result["granted_scopes"], ["repo", "read:org"])
        self.assertEqual(result["rate_limit_remaining"], "4999")

    def test_leitura_de_conteudo_e_branches(self):
        fake = FakeUrlopen(FakeResponse({"name": "arquivo.py", "content": "cGF5bG9hZA=="}))
        connector = GitHubConnector(transport=HttpTransport(urlopen=fake))
        result = connector.execute("get_contents", {}, TOKEN_GITHUB,
                                   {"repository": "owner/repo", "path": "src/arquivo.py"})
        self.assertEqual(result.data["name"], "arquivo.py")
        self.assertIn("/repos/owner/repo/contents/src/arquivo.py", fake.calls[0]["url"])

    def test_path_para_fora_do_repositorio_e_recusado(self):
        connector = GitHubConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("get_contents", {}, TOKEN_GITHUB,
                              {"repository": "owner/repo", "path": "../../etc/passwd"})
        self.assertEqual(ctx.exception.error_type, "invalid_input")

    def test_repositorio_malformado_e_recusado(self):
        connector = GitHubConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("issues", {}, TOKEN_GITHUB, {"repository": "sem-barra"})
        self.assertEqual(ctx.exception.error_type, "invalid_input")

    def test_criar_issue_valida_titulo(self):
        fake = FakeUrlopen(FakeResponse({"number": 7}, status=201))
        connector = GitHubConnector(transport=HttpTransport(urlopen=fake))
        result = connector.execute("create_issue", {}, TOKEN_GITHUB,
                                   {"repository": "owner/repo", "title": "Bug teste",
                                    "body": "descrição"})
        self.assertEqual(result.data["number"], 7)
        self.assertEqual(fake.calls[0]["method"], "POST")
        with self.assertRaises(ConnectorError):
            connector.execute("create_issue", {}, TOKEN_GITHUB,
                              {"repository": "owner/repo", "title": ""})

    def test_criar_branch_valida_nome_e_origem(self):
        fake = FakeUrlopen(FakeResponse({"object": {"sha": "abc123"}}))
        connector = GitHubConnector(transport=HttpTransport(urlopen=fake))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("create_branch", {}, TOKEN_GITHUB,
                              {"repository": "owner/repo", "branch": "-x"})
        self.assertEqual(ctx.exception.error_type, "invalid_input")
        self.assertEqual(fake.calls, [])

    def test_operacao_desconhecida_e_unsupported_operation(self):
        connector = GitHubConnector(transport=HttpTransport(urlopen=FakeUrlopen()))
        with self.assertRaises(ConnectorError) as ctx:
            connector.execute("apagar_repositorio", {}, TOKEN_GITHUB,
                              {"repository": "owner/repo"})
        self.assertEqual(ctx.exception.error_type, "unsupported_operation")


class LocalStorageConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = {"root": str(self.root)}
        self.connector = LocalStorageConnector()

    def tearDown(self):
        self.tmp.cleanup()

    def test_teste_confirma_raiz_e_gravacao(self):
        self.assertTrue(self.connector.test(self.config, None)["ok"])

    def test_escrita_com_hash_e_leitura_com_hash_igual(self):
        import base64
        conteudo = base64.b64encode(b"relatorio de teste").decode()
        gravado = self.connector.execute("write_file", self.config, None,
                                         {"path": "relatorios/a.txt",
                                          "content_base64": conteudo})
        self.assertEqual(gravado.status, 201)
        lido = self.connector.execute("read_file", self.config, None,
                                      {"path": "relatorios/a.txt"})
        self.assertEqual(lido.data["sha256"], gravado.data["sha256"])
        self.assertEqual(base64.b64decode(lido.data["content_base64"]),
                         b"relatorio de teste")

    def test_caminho_para_fora_da_raiz_e_negado(self):
        with self.assertRaises(ConnectorError) as ctx:
            self.connector.execute("read_file", self.config, None,
                                   {"path": "../../etc/passwd"})
        self.assertEqual(ctx.exception.error_type, "invalid_input")

    def test_listagem_mostra_arquivos(self):
        (self.root / "nota.md").write_text("oi", encoding="utf-8")
        listing = self.connector.execute("list_files", self.config, None, {})
        self.assertEqual([item["path"] for item in listing.data], ["nota.md"])


class ExportConnectorTests(unittest.TestCase):
    def test_manifesto_nao_promete_sincronizacao_automatica(self):
        connector = ExportConnector("chatgpt_export")
        self.assertFalse(connector.manifest.capabilities & {"automatic_sync"})
        self.assertEqual(connector.manifest.auth_method, "user_export")

    def test_inspect_export_confirma_importacao_manual(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "conversations.json"
            arquivo.write_text("[]", encoding="utf-8")
            connector = ExportConnector("chatgpt_export")
            result = connector.test({"export_path": str(arquivo)}, None)
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"], "manual_import")
            self.assertFalse(result["automatic_sync"])

    def test_arquivo_inexistente_e_not_found(self):
        connector = ExportConnector("claude_export")
        with self.assertRaises(ConnectorError) as ctx:
            connector.test({"export_path": "/nao/existe.json"}, None)
        self.assertEqual(ctx.exception.error_type, "not_found")

    def test_import_sem_handler_e_unsupported_operation(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "conversations.json"
            arquivo.write_text("[]", encoding="utf-8")
            connector = ExportConnector("chatgpt_export")
            with self.assertRaises(ConnectorError) as ctx:
                connector.execute("import", {"export_path": str(arquivo)}, None, {})
            self.assertEqual(ctx.exception.error_type, "unsupported_operation")

    def test_import_com_handler_e_encaminhado(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "conversations.json"
            arquivo.write_text("[]", encoding="utf-8")
            chamado = {}
            def handler(config, arguments):
                chamado.update(arguments)
                return {"imported": 3}
            connector = ExportConnector("chatgpt_export")
            result = connector.execute("import", {"export_path": str(arquivo),
                                                  "_import_handler": handler},
                                       None, {"project": "projeto-a"})
            self.assertEqual(result.data, {"imported": 3})
            self.assertEqual(chamado, {"project": "projeto-a"})


class RegistryTests(unittest.TestCase):
    def test_conectores_padrao_sem_colisao_de_provedor(self):
        conectores = default_connectors()
        self.assertEqual(len(conectores), len(set(conectores)))
        self.assertGreaterEqual(len(conectores), 8)
        for provider, connector in conectores.items():
            self.assertEqual(provider, connector.manifest.provider)
            self.assertTrue(connector.manifest.capabilities)


if __name__ == "__main__":
    unittest.main()
