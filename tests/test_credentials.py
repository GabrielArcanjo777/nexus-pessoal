"""B9: armazenamento local de credenciais de provedor (BYOK) protegido pelo SO.

Regras destes testes:
- Só valores FICTÍCIOS. Nenhum teste lê o Credential Manager do Windows nem
  variáveis de ambiente reais de segredo: o ambiente é isolado com
  `patch.dict` e as chaves de provedor são removidas antes de construir o
  adaptador (o valor original nunca é lido para comparação nem impresso).
- Diretórios temporários apenas.
- HTTP vai para um servidor mock em 127.0.0.1, porta efêmera, encerrado em
  cada teste; o opener ignora proxies, então nada sai da máquina.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agent.adapters import AnthropicMessagesProvider, OpenAIResponsesProvider
from agent.gateway import ConnectionState, ProviderUnavailable

SEGREDO = "sk-teste-ficticio-123"
OUTRO_SEGREDO = "sk-outro-ficticio-456"
VARIAVEIS_DE_SEGREDO = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN")
VARIAVEIS_DE_CONFIG = ("ANTHROPIC_MODEL", "OPENAI_MODEL", "ANTHROPIC_MAX_TOKENS", "ANTHROPIC_API_VERSION")

SOMENTE_WINDOWS = unittest.skipUnless(sys.platform == "win32", "DPAPI só existe no Windows")


def _formas(valor: str) -> list[bytes]:
    """Todas as codificações em que o segredo poderia vazar para um arquivo."""
    bruto = valor.encode("utf-8")
    return [bruto, valor.encode("utf-16-le"), valor.encode("utf-16-be"),
            base64.b64encode(bruto), base64.urlsafe_b64encode(bruto), bruto.hex().encode()]


@contextlib.contextmanager
def ambiente_isolado(**definir: str):
    """Ambiente sem chaves de provedor; o valor real, se houver, não é lido."""
    with patch.dict(os.environ):
        for nome in VARIAVEIS_DE_SEGREDO + VARIAVEIS_DE_CONFIG:
            os.environ.pop(nome, None)
        os.environ.update(definir)
        yield


def _store(diretorio):
    from agent.credentials import CredentialStore
    return CredentialStore(diretorio)


# ----------------------------------------------------------- servidor mock
class _Mock(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - API do http.server
        tamanho = int(self.headers.get("Content-Length") or 0)
        corpo = self.rfile.read(tamanho)
        self.server.recebidos.append({"path": self.path, "headers": dict(self.headers.items()),
                                      "body": json.loads(corpo or b"{}")})
        modo = self.server.modo
        if modo == "eco_401" or modo == "eco_400":
            # Provedor hostil/descuidado que devolve a credencial no corpo do erro.
            codigo = 401 if modo == "eco_401" else 400
            payload = {"error": {"message": f"chave recebida: {self.headers.get('Authorization')}"}}
            self._responder(codigo, payload)
            return
        if self.path.endswith("/messages"):
            payload = {"id": "msg_mock", "type": "message", "role": "assistant", "model": "modelo-ficticio",
                       "content": [{"type": "text", "text": "Resposta mock."}],
                       "stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 2}}
        else:
            payload = {"model": "modelo-ficticio", "usage": {},
                       "output": [{"content": [{"type": "output_text", "text": "Resposta mock."}]}]}
        self._responder(200, payload)

    def _responder(self, codigo, payload):
        dados = json.dumps(payload).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def log_message(self, *_args):  # silencia o log no stderr
        pass


class ServidorMockCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.raiz = Path(self.tmp.name)
        self.dir_credenciais = self.raiz / ".ai-agent" / "credentials"
        self.servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Mock)
        self.servidor.daemon_threads = True
        self.servidor.recebidos = []
        self.servidor.modo = "ok"
        self.thread = threading.Thread(target=self.servidor.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.servidor.server_address[1]}/v1"
        # Opener sem proxy: a requisição não sai de 127.0.0.1 em nenhuma hipótese.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._sem_proxy = patch("urllib.request.urlopen",
                                side_effect=lambda req, timeout=None: opener.open(req, timeout=timeout))
        self._sem_proxy.start()

    def tearDown(self):
        self._sem_proxy.stop()
        self.servidor.shutdown()
        self.servidor.server_close()
        self.tmp.cleanup()

    def varrer(self, segredos=(SEGREDO,), exceto_sufixo=".dpapi"):
        """Nenhum arquivo do diretório temporário (fora o .dpapi) contém o segredo."""
        vistos = 0
        for caminho in self.raiz.rglob("*"):
            if not caminho.is_file():
                continue
            vistos += 1
            conteudo = caminho.read_bytes()
            for segredo in segredos:
                for forma in _formas(segredo):
                    if caminho.suffix == exceto_sufixo:
                        # O .dpapi também não pode ter o valor em claro.
                        self.assertNotIn(forma, conteudo, f"segredo em claro em {caminho.name}")
                    else:
                        self.assertNotIn(forma, conteudo, f"segredo vazou para {caminho.name}")
        return vistos


# ------------------------------------------------------------------- store
@SOMENTE_WINDOWS
class CredentialStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name) / "credentials"

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_com_valor_ficticio(self):
        store = _store(self.dir)
        self.assertIsNone(store.get("anthropic"))
        self.assertFalse(store.has("anthropic"))
        store.set("anthropic", SEGREDO)
        self.assertTrue(store.has("anthropic"))
        self.assertEqual(store.get("anthropic"), SEGREDO)
        # Outra instância (mesmo usuário) lê o mesmo arquivo.
        self.assertEqual(_store(self.dir).get("anthropic"), SEGREDO)
        store.set("anthropic", OUTRO_SEGREDO)  # sobrescreve
        self.assertEqual(store.get("anthropic"), OUTRO_SEGREDO)
        self.assertTrue(store.delete("anthropic"))
        self.assertFalse(store.has("anthropic"))
        self.assertIsNone(store.get("anthropic"))
        self.assertFalse(store.delete("anthropic"))

    def test_arquivo_gravado_nao_contem_valor_em_claro(self):
        store = _store(self.dir)
        store.set("openai", SEGREDO)
        arquivos = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(arquivos, ["openai.dpapi"], "nada além do arquivo cifrado, nem temporário")
        conteudo = (self.dir / "openai.dpapi").read_bytes()
        for forma in _formas(SEGREDO):
            self.assertNotIn(forma, conteudo)

    def test_status_e_has_nao_devolvem_valor(self):
        store = _store(self.dir)
        store.set("anthropic", SEGREDO)
        status = store.status()
        self.assertEqual(status, {"anthropic": True, "openai": False})
        self.assertTrue(all(isinstance(v, bool) for v in status.values()))
        self.assertIs(store.has("anthropic"), True)
        self.assertNotIn(SEGREDO, json.dumps(status))

    def test_repr_e_str_mascarados(self):
        store = _store(self.dir)
        store.set("anthropic", SEGREDO)
        store.get("anthropic")
        for texto in (repr(store), str(store), repr(vars(store))):
            self.assertNotIn(SEGREDO, texto)

    def test_provedor_fora_da_lista_recusado_sem_eco(self):
        from agent.credentials import UnknownProvider
        store = _store(self.dir)
        for nome in ("gemini", "Anthropic", "../anthropic", "anthropic/../x", "", SEGREDO):
            for chamada in (lambda: store.set(nome, SEGREDO), lambda: store.get(nome),
                            lambda: store.has(nome), lambda: store.delete(nome)):
                with self.assertRaises(UnknownProvider) as pego:
                    chamada()
                self.assertNotIn(SEGREDO, str(pego.exception))
        self.assertFalse(self.dir.exists() and any(self.dir.iterdir()))

    def test_valor_invalido_recusado_sem_eco(self):
        from agent.credentials import CredentialError
        store = _store(self.dir)
        for ruim in ("", "   ", "sk-com\nquebra", "sk-com\rcr", "sk com espaco", "sk-\x00nulo", None, b"sk-bytes"):
            with self.assertRaises((CredentialError, TypeError)) as pego:
                store.set("anthropic", ruim)
            if isinstance(ruim, str) and ruim.strip():
                self.assertNotIn(ruim, str(pego.exception))
        self.assertFalse(store.has("anthropic"))

    def test_arquivo_corrompido_falha_sem_vazar(self):
        from agent.credentials import CredentialError
        store = _store(self.dir)
        store.set("anthropic", SEGREDO)
        alvo = self.dir / "anthropic.dpapi"
        dados = bytearray(alvo.read_bytes())
        dados[-5] ^= 0xFF
        alvo.write_bytes(bytes(dados))
        with self.assertRaises(CredentialError) as pego:
            store.get("anthropic")
        self.assertNotIn(SEGREDO, str(pego.exception))
        self.assertIsNone(pego.exception.__cause__)
        self.assertTrue(pego.exception.__suppress_context__)

    def test_arquivo_de_um_provedor_nao_vale_para_outro(self):
        """A entropia por provedor impede trocar arquivos de lugar em silêncio."""
        from agent.credentials import CredentialError
        store = _store(self.dir)
        store.set("openai", SEGREDO)
        (self.dir / "anthropic.dpapi").write_bytes((self.dir / "openai.dpapi").read_bytes())
        with self.assertRaises(CredentialError):
            store.get("anthropic")


class PlataformaNaoSuportadaTests(unittest.TestCase):
    def test_outro_so_recusa_e_nao_grava_texto_puro(self):
        from agent.credentials import CredentialStore, UnsupportedPlatform
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            destino = Path(tmp) / "credentials"
            with patch("agent.credentials.sys.platform", "linux"):
                store = CredentialStore(destino)
                with self.assertRaises(UnsupportedPlatform) as pego:
                    store.set("anthropic", SEGREDO)
                with self.assertRaises(UnsupportedPlatform):
                    store.get("anthropic")
            self.assertNotIn(SEGREDO, str(pego.exception))
            arquivos = [p for p in Path(tmp).rglob("*") if p.is_file()]
            self.assertEqual(arquivos, [])


# ---------------------------------------------------------------- adapters
class LeitorEspiao:
    """Leitor injetável que conta acessos; prova que availability() não decifra."""

    def __init__(self, valores):
        self.valores = dict(valores)
        self.gets = 0

    def has(self, provider):
        return provider in self.valores

    def get(self, provider):
        self.gets += 1
        return self.valores.get(provider)


class AdapterComStoreTests(ServidorMockCase):
    def _anthropic(self, store, **kw):
        return AnthropicMessagesProvider(base_url=self.base_url, credential_store=store, **kw)

    def test_sem_env_e_sem_store_continua_nao_configurado(self):
        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            provider = self._anthropic(None)
            disp = provider.availability()
        self.assertFalse(disp.available)
        self.assertEqual(disp.resolved_state(), ConnectionState.NOT_CONFIGURED)
        self.assertIn("ANTHROPIC_API_KEY", disp.requires)

    def test_store_vazio_continua_nao_configurado(self):
        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            disp = self._anthropic(LeitorEspiao({})).availability()
        self.assertFalse(disp.available)
        self.assertIn("ANTHROPIC_API_KEY", disp.requires)

    def test_modelo_continua_vindo_do_ambiente(self):
        with ambiente_isolado():
            disp = self._anthropic(LeitorEspiao({"anthropic": SEGREDO})).availability()
        self.assertFalse(disp.available)
        self.assertIn("ANTHROPIC_MODEL", disp.requires)
        self.assertNotIn("ANTHROPIC_API_KEY", disp.requires)

    def test_availability_diz_a_origem_sem_decifrar_nem_mostrar_valor(self):
        leitor = LeitorEspiao({"anthropic": SEGREDO})
        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            provider = self._anthropic(leitor)
            disp = provider.availability()
        self.assertTrue(disp.available)
        self.assertIn("armazenamento protegido", disp.reason)
        self.assertEqual(leitor.gets, 0, "availability() não pode decifrar a credencial")
        self.assertNotIn(SEGREDO, json.dumps(disp.to_dict()))
        self.assertNotIn(SEGREDO, repr(provider))
        self.assertNotIn(SEGREDO, str(provider))

    def test_variavel_de_ambiente_tem_precedencia_sobre_o_store(self):
        leitor = LeitorEspiao({"anthropic": SEGREDO})
        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio", ANTHROPIC_API_KEY=OUTRO_SEGREDO):
            provider = self._anthropic(leitor)
            disp = provider.availability()
            provider.send("ola", {})
        self.assertIn("ambiente", disp.reason)
        self.assertEqual(leitor.gets, 0)
        cabecalhos = {k.lower(): v for k, v in self.servidor.recebidos[-1]["headers"].items()}
        self.assertEqual(cabecalhos["authorization"], f"Bearer {OUTRO_SEGREDO}")
        self.assertNotIn(OUTRO_SEGREDO, repr(provider))

    @SOMENTE_WINDOWS
    def test_anthropic_com_store_real_envia_header_correto_ao_mock_local(self):
        store = _store(self.dir_credenciais)
        store.set("anthropic", SEGREDO)
        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            provider = self._anthropic(store)
            self.assertTrue(provider.availability().available)
            resultado = provider.send("contexto", {})
        self.assertEqual(resultado["text"], "Resposta mock.")
        recebido = self.servidor.recebidos[-1]
        self.assertEqual(recebido["path"], "/v1/messages")
        cabecalhos = {k.lower(): v for k, v in recebido["headers"].items()}
        self.assertEqual(cabecalhos["authorization"], f"Bearer {SEGREDO}")
        self.assertEqual(recebido["body"]["model"], "modelo-ficticio")
        self.assertNotIn(SEGREDO, json.dumps(recebido["body"]))
        self.assertNotIn(SEGREDO, json.dumps(resultado))
        self.assertNotIn(SEGREDO, repr(provider))

    @SOMENTE_WINDOWS
    def test_openai_com_store_real_envia_header_correto_ao_mock_local(self):
        store = _store(self.dir_credenciais)
        store.set("openai", SEGREDO)
        with ambiente_isolado(OPENAI_MODEL="modelo-ficticio"):
            provider = OpenAIResponsesProvider(base_url=self.base_url, credential_store=store)
            disp = provider.availability()
            resultado = provider.send("contexto", {})
        self.assertTrue(disp.available)
        self.assertIn("armazenamento protegido", disp.reason)
        self.assertEqual(resultado["text"], "Resposta mock.")
        recebido = self.servidor.recebidos[-1]
        self.assertEqual(recebido["path"], "/v1/responses")
        cabecalhos = {k.lower(): v for k, v in recebido["headers"].items()}
        self.assertEqual(cabecalhos["authorization"], f"Bearer {SEGREDO}")
        self.assertNotIn(SEGREDO, repr(provider))

    def test_chave_nunca_aparece_em_mensagens_de_excecao(self):
        leitor = LeitorEspiao({"anthropic": SEGREDO, "openai": SEGREDO})
        for modo in ("eco_401", "eco_400"):
            self.servidor.modo = modo
            with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio", OPENAI_MODEL="modelo-ficticio"):
                for provider in (self._anthropic(leitor),
                                 OpenAIResponsesProvider(base_url=self.base_url, credential_store=leitor)):
                    with self.assertRaises(ProviderUnavailable) as pego:
                        provider.send("ola", {})
                    self.assertNotIn(SEGREDO, str(pego.exception))
                    self.assertNotIn(SEGREDO, repr(pego.exception))
                    if modo == "eco_400":
                        # Prova de que o eco chegou e foi omitido, não ignorado.
                        self.assertIn("[credencial omitida]", str(pego.exception))
        self.assertEqual(len(self.servidor.recebidos), 4, "o mock precisava ter recebido as chamadas")

    def test_falha_ao_ler_store_vira_erro_tipado_sem_vazar(self):
        from agent.credentials import CredentialError

        class Quebrado(LeitorEspiao):
            def get(self, provider):
                raise CredentialError("Não foi possível decifrar.")

        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            provider = self._anthropic(Quebrado({"anthropic": SEGREDO}))
            with self.assertRaises(ProviderUnavailable):
                provider.send("ola", {})
        self.assertEqual(self.servidor.recebidos, [], "sem chave legível, nada é enviado")


# ------------------------------------------------------------ fluxo inteiro
@SOMENTE_WINDOWS
class VarreduraDoFluxoTests(ServidorMockCase):
    """Fluxo real pelo Gateway (sucesso e falha) e varredura do diretório."""

    def test_nenhum_arquivo_alem_do_dpapi_contem_o_valor(self):
        from agent.context_core import ContextPort
        from agent.gateway import Gateway, ProviderRegistry
        from agent.storage import Storage

        projeto = self.raiz / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(
            "# AOP — Exemplo\n\n## Contexto\nProjeto de teste.\n\n## Responsabilidades\nLimites: nenhum.\n\n"
            "## Requisitos\nCritérios de aceite: teste.\n\n## Supervisão humana (HITL)\nAprovação humana.\n",
            encoding="utf-8")
        dados = self.raiz / ".ai-agent"
        store = _store(self.dir_credenciais)
        store.set("anthropic", SEGREDO)

        with ambiente_isolado(ANTHROPIC_MODEL="modelo-ficticio"):
            core = ContextPort(Storage(dados / "agent.db", dados / "events.jsonl"), vault=self.raiz / "vault")
            try:
                core.sync()
                registro = ProviderRegistry()
                registro.register(AnthropicMessagesProvider(base_url=self.base_url, credential_store=store))
                gateway = Gateway(core, registro)
                status = gateway.status()
                ok = gateway.send("anthropic", "exemplo", "Retomar o trabalho")
                self.servidor.modo = "eco_401"
                with self.assertRaises(ProviderUnavailable) as pego:
                    gateway.send("anthropic", "exemplo", "Tentar de novo")
            finally:
                core.close()

        self.assertNotIn(SEGREDO, json.dumps(status, default=str))
        self.assertNotIn(SEGREDO, json.dumps(ok, default=str))
        self.assertNotIn(SEGREDO, str(pego.exception))
        self.assertEqual(len(self.servidor.recebidos), 2)
        self.assertTrue((dados / "events.jsonl").exists())
        self.assertTrue((self.dir_credenciais / "anthropic.dpapi").exists())
        self.assertGreaterEqual(self.varrer(), 4)


if __name__ == "__main__":
    unittest.main()
