"""As IAs por chave e o Ollama, com um servidor de mentira que fala o formato das APIs oficiais."""
from __future__ import annotations

import json
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from test_caderno import Base, Servidor

from agent import caderno_web, conexoes
from agent.conexoes import Falha, Resposta
from agent.conversa import Conversas
from agent.ias import NOMES, Ias

CHAVE = "sk-ficticia-1234567890"
MODELOS = ["models/x-3.9-flash", "models/x-3.10-flash", "x-embedding", "x-image-2", "x-pro", "y-tts", "z:free"]


class _Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _json(self, dados, status=200, **cabecalhos):
        corpo = json.dumps(dados).encode()
        self.send_response(status)
        for nome, valor in {"Content-Type": "application/json", "Content-Length": str(len(corpo)), **cabecalhos}.items():
            self.send_header(nome, valor)
        self.end_headers()
        self.wfile.write(corpo)

    def _anotar(self, corpo=None):
        self.server.pedidos.append({"caminho": self.path, "chave": self.headers.get("Authorization"), "corpo": corpo})

    def do_GET(self):
        self._anotar()
        modo = self.server.modo
        if modo == "desvio":
            return self._json({}, 302, Location=self.server.outro + self.path)
        if self.path.startswith("/outra-regiao") or (self.path != "/api/tags" and self.headers.get("Authorization") != "Bearer " + CHAVE):
            return self._json([{"error": {"message": "API key not valid. Please pass a valid API key.", "code": 400}}], 400)
        if self.path == "/api/tags":
            return self._json({"models": [{"name": n} for n in self.server.locais] + [{"name": "grande:cloud"}, {"name": "longe", "remote_host": "https://ollama.com"}]})
        if self.path == "/v1/models":
            return self._json({"data": [{"id": m} for m in MODELOS]})
        return self._json({"data": {}})

    def _pedaco(self, texto):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(texto), texto))
        self.wfile.flush()

    def do_POST(self):
        corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._anotar(corpo)
        modo = self.server.modo
        erros = {"sem-credito": (402, "Insufficient Balance"), "limite": (429, "Rate limit reached"), "fora": (401, "Authentication Fails"), "sumiu": (404, "Model not exist"),
                 "grande": (400, "This model's maximum context length is 100 tokens"), "eco": (400, f"campo ruim em {CHAVE}"), "caido": (503, "")}
        if modo in erros:
            return self._json({"error": {"message": erros[modo][1]}}, erros[modo][0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            if self.path == "/api/chat":
                for parte in ("<think>será", " que sim?</think>\n", "Sinal ", "no Pix ✅"):
                    self._pedaco(json.dumps({"message": {"content": parte}, "done": False}).encode() + b"\n")
                self._pedaco(json.dumps({"message": {"content": ""}, "done": True, "done_reason": "stop"}).encode() + b"\n")
            else:
                def dizer(texto=None, fim=None, **mais):
                    return b"data: " + json.dumps({"model": "x-3.10-flash-real", "choices": [{"delta": {"content": texto, **mais}, "finish_reason": fim}]}, ensure_ascii=False).encode() + b"\n\n"
                self._pedaco(b": ainda aqui\n\n")
                self._pedaco(dizer(None, reasoning_content="pensando"))
                primeiro = dizer("Sinal ")
                self._pedaco(primeiro[:20])  # a rede corta onde quer
                self._pedaco(primeiro[20:])
                if modo == "lento":
                    self.server.solta.wait(20)
                if modo == "erro-no-meio":
                    self._pedaco(b'data: {"error": {"code": 429, "message": "quota"}}\n\n')
                if modo == "caiu":
                    self.wfile.flush()
                    self.connection.shutdown(2)
                    return None
                self._pedaco(dizer("no Pix ✅"))
                self._pedaco(dizer("", "length" if modo == "cortada" else "stop"))
                self._pedaco(b"data: [DONE]\n\n")
            self._pedaco(b"")
        except OSError:
            pass
        return None


class ComApi(Base):
    def setUp(self):
        super().setUp()
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        self.api.daemon_threads = True
        self.api.pedidos, self.api.modo, self.api.locais, self.api.solta = [], "", ["qwen3:8b"], threading.Event()
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        for fim in (self.api.server_close, self.api.shutdown, self.api.solta.set):
            self.addCleanup(fim)
        self.base = f"http://127.0.0.1:{self.api.server_port}"
        self.ias = self.apontar(Ias(self.dados))
        self.conversas = Conversas(self.caderno, {}, threading.Lock(), self.ias)

    def apontar(self, ias):
        for conexao in ias.todas.values():
            if hasattr(conexao, "enderecos"):
                conexao.enderecos = (self.base,) if conexao.chave == "ollama" else (self.base + "/v1",)
        return ias

    def conectar(self, *quais):
        for ia in quais:
            self.ias.pegar(ia).conectar(CHAVE)

    def perguntar(self, ia="deepseek", texto="Como cobrar?"):
        return self.ias.pegar(ia).perguntar(texto, Resposta(ia))

    def falar(self, slug, ia, texto="", **mais):
        aberta = self.conversas.enviar(slug, ia, texto, **mais)["id"]
        for _ in range(400):
            visto = self.conversas.ver(slug, aberta)
            if visto["andamento"]["fim"]:
                return visto
            time.sleep(0.025)
        self.fail("A resposta não chegou.")


class ChaveTest(ComApi):
    def test_chave_e_conferida_e_guardada_cifrada(self):
        gemini = self.ias.pegar("gemini")
        self.assertEqual(gemini.situacao()["estado"], "chave")
        with self.assertRaisesRegex(Falha, "não aceitou a chave"):
            gemini.conectar("sk-errada-000000")
        for ruim in ("", "curta", "com espaço no meio", "chave\r\nX-Outro: 1", "çhave-com-acento"):
            with self.assertRaises(ValueError):
                gemini.conectar(ruim)
        self.assertEqual(gemini.situacao()["estado"], "chave")
        gemini.conectar(f"  {CHAVE}\n")
        visto = gemini.situacao()
        self.assertEqual(visto["estado"], "pronto")
        self.assertNotIn(CHAVE, json.dumps(visto))
        for arquivo in Path(self.pasta).rglob("*"):
            if arquivo.is_file():
                self.assertNotIn(CHAVE.encode(), arquivo.read_bytes(), arquivo)
        self.assertEqual(self.apontar(Ias(self.dados)).pegar("gemini").situacao()["estado"], "pronto")
        gemini.esquecer()
        self.assertEqual(gemini.situacao()["estado"], "chave")
        with self.assertRaisesRegex(Falha, "Falta a chave"):
            self.perguntar("gemini")

    def test_qwen_acha_a_regiao_da_chave(self):
        qwen = self.ias.pegar("qwen")
        qwen.enderecos = (self.base + "/outra-regiao", self.base + "/v1")
        qwen.conectar(CHAVE)
        qwen.perguntar("oi", Resposta("qwen"))
        self.assertEqual(self.api.pedidos[-1]["caminho"], "/v1/chat/completions")

    def test_openrouter_confere_a_chave_antes_da_lista(self):
        self.conectar("openrouter")
        self.assertEqual([p["caminho"] for p in self.api.pedidos], ["/v1/key", "/v1/models"])

    def test_nao_leva_a_chave_para_outro_endereco(self):
        outra = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        outra.pedidos, outra.modo = [], ""
        threading.Thread(target=outra.serve_forever, daemon=True).start()
        self.addCleanup(outra.server_close)
        self.addCleanup(outra.shutdown)
        self.api.modo, self.api.outro = "desvio", f"http://127.0.0.1:{outra.server_port}"
        with self.assertRaises(Falha):
            self.conectar("grok")
        self.assertEqual(outra.pedidos, [])

    def test_enderecos_de_fabrica_sao_https_ou_desta_maquina(self):
        for conexao in Ias(self.dados).todas.values():
            for endereco in getattr(conexao, "enderecos", ()):
                self.assertTrue(endereco.startswith("https://") or endereco == "http://127.0.0.1:11434", endereco)


class ModeloTest(ComApi):
    def test_lista_so_o_que_conversa_e_escolhe_o_mais_novo(self):
        self.conectar("gemini")
        gemini = self.ias.pegar("gemini")
        self.assertEqual(gemini.modelos(), ["z:free", "x-3.10-flash", "x-3.9-flash", "x-pro"])
        self.assertEqual(gemini.modelo(), "x-3.10-flash")
        gemini.escolher("x-pro")
        self.perguntar("gemini")
        self.assertEqual(self.api.pedidos[-1]["corpo"]["model"], "x-pro")
        with self.assertRaises(ValueError):
            gemini.escolher("outro")


class PerguntaApiTest(ComApi):
    def test_resposta_chega_em_pedacos(self):
        self.conectar("deepseek")
        resposta = self.perguntar(texto="É ação? 🎂")
        self.assertEqual((resposta.texto, resposta.modelo), ("Sinal no Pix ✅", "x-3.10-flash-real"))
        pedido = self.api.pedidos[-1]
        self.assertEqual(pedido["chave"], "Bearer " + CHAVE)
        self.assertEqual([m["role"] for m in pedido["corpo"]["messages"]], ["system", "user"])
        self.assertEqual(pedido["corpo"]["messages"][1]["content"], "É ação? 🎂")

    def test_erro_vira_frase_que_ajuda_e_nao_mostra_a_chave(self):
        self.conectar("deepseek")
        for modo, frase in (("sem-credito", "Acabou o crédito"), ("limite", "limite do DeepSeek"), ("sumiu", "Escolha outro"), ("grande", "grande demais"),
                            ("caido", "fora do ar"), ("eco", "campo ruim"), ("erro-no-meio", "limite do DeepSeek"), ("caiu", "caiu no meio"), ("fora", "não aceitou a chave")):
            self.api.modo = modo
            with self.subTest(modo), self.assertRaisesRegex(Falha, frase) as erro:
                self.perguntar()
            self.assertNotIn(CHAVE, str(erro.exception))
        self.assertEqual(self.ias.pegar("deepseek").situacao()["estado"], "chave")
        self.api.modo = "cortada"
        self.conectar("deepseek")
        self.assertIn("parou aqui", self.perguntar().texto)

    def test_parar_e_tempo_maximo(self):
        self.conectar("deepseek")
        self.api.modo = "lento"
        with mock.patch.object(conexoes, "TEMPO_MAXIMO", 0.6), self.assertRaisesRegex(Falha, "sem terminar"):
            self.perguntar()
        slug, _ = self.loja()
        aberta = self.conversas.enviar(slug, "deepseek", "oi")["id"]
        for _ in range(200):
            if self.conversas.ver(slug, aberta)["andamento"]["texto"]:
                break
            time.sleep(0.02)
        self.conversas.parar(slug, aberta)
        for _ in range(200):
            visto = self.conversas.ver(slug, aberta)
            if visto["andamento"]["fim"]:
                break
            time.sleep(0.02)
        ultima = visto["mensagens"][-1]
        self.assertEqual((ultima["quem"], ultima["texto"], ultima["parada"]), ("deepseek", "Sinal", True))

    def test_sem_internet(self):
        self.conectar("grok")
        self.ias.ajustes.mudar("grok", endereco="http://127.0.0.1:9")
        with self.assertRaisesRegex(Falha, "Confira a internet"):
            self.perguntar("grok")

    def test_a_conversa_passa_de_uma_para_a_outra(self):
        slug, _ = self.loja()
        self.conectar("deepseek", "qwen")
        visto = self.falar(slug, "deepseek", "Como cobrar o cliente?")
        self.falar(slug, "ollama", conversa_id=visto["id"], conferir=True) if self.ias.pegar("ollama").situacao()["estado"] == "pronto" else self.fail()
        self.falar(slug, "qwen", "E depois?", conversa_id=visto["id"])
        enviado = self.api.pedidos[-1]["corpo"]["messages"][1]["content"]
        for parte in ("50% de sinal", "### DeepSeek\nSinal no Pix", "### Ollama\nSinal no Pix"):
            self.assertIn(parte, enviado)


class OllamaTest(ComApi):
    def test_situacao(self):
        ollama = self.ias.pegar("ollama")
        self.assertEqual((ollama.situacao()["estado"], ollama.situacao()["modelos"]), ("pronto", ["qwen3:8b"]))
        self.api.locais = []
        self.assertEqual(ollama.situacao()["estado"], "baixar")
        ollama.enderecos = ("http://127.0.0.1:9",)
        self.assertEqual(ollama.situacao()["estado"], "abrir")

    def test_pergunta_sem_chave_com_janela_que_cabe_a_conversa(self):
        ollama = self.ias.pegar("ollama")
        ollama.situacao()
        self.assertEqual(self.perguntar("ollama", "a" * 45_000).texto, "Sinal no Pix ✅")
        pedido = self.api.pedidos[-1]
        self.assertIsNone(pedido["chave"])
        self.assertGreaterEqual(pedido["corpo"]["options"]["num_ctx"], 45_000 // 3)
        with self.assertRaises(ValueError):
            self.ias.com_chave("ollama")


class RotasIasTest(Servidor):
    def test_a_pessoa_escolhe_quais_aparecem(self):
        def ias():
            return json.loads(self.pedir("GET", "/api/caderno/ias")[1])["ias"]
        with mock.patch.object(conexoes, "_pastas", lambda: str(self.pasta / "vazia")):
            self.assertEqual([i["chave"] for i in ias()], list(NOMES))
            self.assertEqual([i["chave"] for i in ias() if i["ligada"]], ["claude", "chatgpt"])
            for ia, ligada in (("gemini", True), ("claude", False), ("deepseek", True)):
                self.assertEqual(self.pedir("POST", "/api/caderno/ligar-ia", {"ia": ia, "ligada": ligada})[0], 200)
            self.assertEqual([(i["chave"], i["estado"]) for i in ias() if i["ligada"]], [("chatgpt", "instalar"), ("gemini", "chave"), ("deepseek", "chave")])
        for rota, corpo in (("ligar-ia", {"ia": "nada", "ligada": True}), ("chave", {"ia": "claude", "chave": CHAVE}), ("chave", {"ia": "gemini", "chave": "x y"}),
                            ("modelo", {"ia": "claude", "modelo": "x"}), ("modelo", {"ia": "gemini", "modelo": "x"}), ("entrar", {"ia": "gemini"})):
            self.assertEqual(self.pedir("POST", "/api/caderno/" + rota, corpo)[0], 400, rota)
        self.assertEqual(self.pedir("POST", "/api/caderno/chave", {"ia": "gemini", "chave": CHAVE}, Origin="http://site.mau")[0], 403)

    def test_a_tela_conhece_as_mesmas_ias(self):
        pagina = caderno_web.PAGINA.read_text(encoding="utf-8")
        nomes = dict(re.findall(r'(\w+): "([^"]+)"', re.search(r"const NOME_IA = \{(.+?)\};", pagina)[1]))
        self.assertEqual(nomes, NOMES)
        cores = caderno_web.REDE.read_text(encoding="utf-8")
        for ia in NOMES:
            self.assertRegex(cores, rf'\b{ia}: "#[0-9a-f]{{6}}"')


if __name__ == "__main__":
    unittest.main()
