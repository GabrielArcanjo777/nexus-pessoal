"""A conversa com o Claude e o ChatGPT, com programas de mentira que falam o formato dos oficiais."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_caderno import Base, Servidor

from agent import conexoes, conversa
from agent.conexoes import CONEXOES, Falha, Resposta, perguntar
from agent.conversa import Conversas, Ocupada

FALSO = '''import json, os, sys, time
for fluxo in (sys.stdout, sys.stderr): fluxo.reconfigure(encoding="utf-8")
nome, args = {nome!r}, sys.argv[1:]
casa = os.path.dirname(os.path.abspath(__file__))
modo = open(os.path.join(casa, nome + ".modo")).read()
def diz(**o): print(json.dumps(o), flush=True)
if args[:2] in (["auth", "status"], ["login", "status"]):
    if nome == "claude":
        diz(loggedIn=modo != "fora", authMethod={{"fora": "none", "chave": "api_key"}}.get(modo, "claude.ai"))
    else:
        print("Not logged in" if modo == "fora" else "Logged in using an API key" if modo == "chave" else "Logged in using ChatGPT", file=sys.stderr)
    sys.exit(modo == "fora")
entrada = sys.stdin.buffer.read().decode("utf-8")
open(os.path.join(casa, nome + ".recebeu"), "w", encoding="utf-8").write(json.dumps({{
    "texto": entrada, "args": args, "pasta": os.listdir("."), "chaves": [k for k in os.environ if k.endswith("API_KEY")]}}))
if nome == "claude":
    diz(type="system", subtype="init")
    if modo in ("fora", "limite"):
        diz(type="result", is_error=True, result="Not logged in" if modo == "fora" else "You've hit your limit", api_error=None); sys.exit(1)
    if modo == "mudo": sys.exit(3)
    for parte in ("Vamos usar ", "Pix ✅"):
        diz(type="stream_event", event={{"type": "content_block_delta", "delta": {{"type": "text_delta", "text": parte}}}})
        if modo == "lento": time.sleep(30)
    print("linha que não é JSON", flush=True)
    if modo == "pesquisa":
        diz(type="assistant", message={{"model": "claude-x", "content": [{{"type": "tool_use", "name": "WebSearch", "input": {{"query": "estágio remoto"}}}}]}})
        time.sleep(1)
        diz(type="result", is_error=False, result=open(os.path.join(casa, "resposta.txt"), encoding="utf-8").read()); sys.exit()
    diz(type="assistant", message={{"model": "claude-x"}})
    diz(type="result", is_error=False, result="Vamos usar Pix ✅")
else:
    if modo == "fora": print("Error: Not logged in. Run `codex login`", file=sys.stderr); sys.exit(1)
    diz(type="error", message="Reconnecting... 1/5")
    if modo == "limite": diz(type="turn.failed", error={{"message": "You've hit your usage limit."}}); sys.exit(1)
    diz(type="item.completed", item={{"type": "reasoning", "text": "pensando"}})
    diz(type="item.completed", item={{"type": "agent_message", "text": "O Claude está certo."}})
    diz(type="turn.completed", usage={{}})
'''


class ComProgramas(Base):
    def setUp(self):
        super().setUp()
        self.bin = self.pasta / "bin"
        self.bin.mkdir()
        for nome in ("claude", "codex"):
            codigo = self.bin / f"{nome}.py"
            codigo.write_text(FALSO.format(nome=nome), encoding="utf-8")
            if os.name == "nt":  # mesmo tipo de atalho que o npm cria no Windows
                (self.bin / f"{nome}.cmd").write_text(f'@"{sys.executable}" "%~dp0{nome}.py" %*\n', encoding="utf-8")
            else:
                (self.bin / nome).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{codigo}" "$@"\n', encoding="utf-8")
                (self.bin / nome).chmod(0o755)
            self.modo(nome, "plano")
        for remendo in (mock.patch.object(conexoes, "_pastas", lambda: str(self.bin)),
                        mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x"})):
            remendo.start()
            self.addCleanup(remendo.stop)
        self.conversas = Conversas(self.caderno, {}, threading.Lock())

    def modo(self, nome, modo):
        (self.bin / f"{nome}.modo").write_text(modo)

    def recebeu(self, nome):
        return json.loads((self.bin / f"{nome}.recebeu").read_text(encoding="utf-8"))

    def esperar(self, slug, conversa_id, pronto=lambda v: v["andamento"]["fim"]):
        for _ in range(400):
            visto = self.conversas.ver(slug, conversa_id)
            if pronto(visto):
                return visto
            time.sleep(0.025)
        self.fail("A resposta não chegou.")

    def falar(self, slug, ia, texto="", **mais):
        return self.esperar(slug, self.conversas.enviar(slug, ia, texto, **mais)["id"])


class ProgramaTest(ComProgramas):
    def test_situacao(self):
        for modo, estado, conta in (("plano", "pronto", "plano"), ("chave", "pronto", "chave"), ("fora", "entrar", None)):
            for nome in ("claude", "codex"):
                self.modo(nome, modo)
            for conexao in CONEXOES.values():
                visto = conexao.situacao()
                self.assertEqual((visto["estado"], visto["conta"]), (estado, conta), conexao.nome)
        with mock.patch.object(conexoes, "_pastas", lambda: str(self.pasta)):
            self.assertEqual({c.situacao()["estado"] for c in CONEXOES.values()}, {"instalar"})
            with self.assertRaises(Falha):
                CONEXOES["claude"].entrar()

    def test_pergunta_sem_chave_sem_ferramenta_e_em_pasta_vazia(self):
        for chave, nome in (("claude", "claude"), ("chatgpt", "codex")):
            perguntar(CONEXOES[chave], "É ação? 🎂", Resposta(chave))
            recebeu = self.recebeu(nome)
            self.assertIn("É ação? 🎂", recebeu["texto"])
            self.assertEqual((recebeu["pasta"], recebeu["chaves"]), ([], []))
            self.assertNotIn("ação?", " ".join(recebeu["args"]))
        args = self.recebeu("codex")["args"]
        self.assertEqual(args[args.index("-s") + 1], "read-only")
        self.assertIn("shell_tool", args)
        args = self.recebeu("claude")["args"] if not perguntar(CONEXOES["claude"], "oi", Resposta("claude")).erro else []
        self.assertEqual(args[args.index("--tools") + 1], "")

    def test_com_internet_so_a_pesquisa_e_ligada(self):
        for chave, nome in (("claude", "claude"), ("chatgpt", "codex")):
            perguntar(CONEXOES[chave], "oi", Resposta(chave, internet=True))
            recebeu = self.recebeu(nome)
            self.assertIn("Nunca invente", recebeu["texto"] + " ".join(recebeu["args"]))
        args = self.recebeu("claude")["args"]
        self.assertEqual((args[args.index("--tools") + 1], args[args.index("--allowedTools") + 1]), ("WebSearch,WebFetch",) * 2)
        args = self.recebeu("codex")["args"]
        self.assertEqual((args[args.index("--web-search") + 1], args[args.index("-s") + 1]), ("live", "read-only"))
        self.assertIn("shell_tool", args)

    def test_erro_vira_frase_que_ajuda(self):
        for chave, nome in (("claude", "claude"), ("chatgpt", "codex")):
            for modo, frase in (("fora", "Entre de novo"), ("limite", "limite do seu plano")):
                self.modo(nome, modo)
                with self.assertRaisesRegex(Falha, frase):
                    perguntar(CONEXOES[chave], "oi", Resposta(chave))
        self.modo("claude", "mudo")
        with self.assertRaisesRegex(Falha, "sem responder"):
            perguntar(CONEXOES["claude"], "oi", Resposta("claude"))

    def test_programa_que_nao_termina_e_fechado(self):
        self.modo("claude", "lento")
        with mock.patch.object(conexoes, "TEMPO_MAXIMO", 1), self.assertRaisesRegex(Falha, "sem terminar"):
            perguntar(CONEXOES["claude"], "oi", Resposta("claude"))
        self.assertFalse(conexoes._ABERTOS)


class ConversaTest(ComProgramas):
    def test_troca_de_ia_leva_a_conversa_e_as_anotacoes(self):
        slug, notas = self.loja()
        visto = self.falar(slug, "claude", "Como cobrar o cliente?")
        self.assertEqual([(m["quem"], m["texto"]) for m in visto["mensagens"]], [("eu", "Como cobrar o cliente?"), ("claude", "Vamos usar Pix ✅")])
        self.assertEqual(set(visto["mensagens"][0]["notas"]), {n["id"] for n in notas if n["tipo"] != "tarefa"})
        visto = self.falar(slug, "chatgpt", conversa_id=visto["id"], conferir=True)
        self.assertEqual([m["quem"] for m in visto["mensagens"]], ["eu", "claude", "eu", "chatgpt"])
        texto = self.recebeu("codex")["texto"]
        for parte in ("50% de sinal", "### Eu\nComo cobrar o cliente?", "### Claude\nVamos usar Pix ✅", conversa.CONFERIR):
            self.assertIn(parte, texto)
        self.assertNotIn("foto dos bolos", texto)  # tarefa de outro assunto

    def test_ia_anota_no_projeto_e_a_outra_recebe(self):
        slug, _ = self.loja()
        antiga = self.caderno.guardar(slug, "decisao", "Prazo de entrega de 3 dias")
        self.modo("claude", "pesquisa")
        (self.bin / "resposta.txt").write_text("Achei 2 vagas.\n\n```nexus\n- Decisão: Só vaga remota de estágio\ntarefa: Mandar o currículo para a Vonex\n"
                                               "decisao: Prazo de entrega de 5 dias\nqualquer: nada\n```\n", encoding="utf-8")
        visto = self.conversas.enviar(slug, "claude", "Procure vagas", internet=True, anotar=True)
        self.assertEqual(self.esperar(slug, visto["id"], lambda v: v["andamento"]["buscando"] or v["andamento"]["fim"])["andamento"]["buscando"], "estágio remoto")
        visto = self.esperar(slug, visto["id"])
        self.assertIn("```nexus", self.recebeu("claude")["texto"])
        ultima = visto["mensagens"][-1]
        self.assertEqual((ultima["texto"], len(ultima["guardadas"])), ("Achei 2 vagas.", 2))
        novas = {n["texto"]: (n["tipo"], n["origem"]) for n in self.caderno.notas(slug) if n["id"] in ultima["guardadas"]}
        self.assertEqual(novas, {"Só vaga remota de estágio": ("decisao", "Claude"), "Mandar o currículo para a Vonex": ("tarefa", "Claude")})
        # Trocar decisão é da pessoa: a antiga continua valendo e a nova só aparece como sugestão.
        self.assertEqual([t["troca"]["id"] for t in ultima["trocas"]], [antiga["id"]])
        self.falar(slug, "chatgpt", "Quais vagas?", conversa_id=visto["id"])
        self.assertIn("Só vaga remota de estágio", self.recebeu("codex")["texto"])
        self.assertNotIn("```nexus", self.recebeu("codex")["texto"])  # sem pedir, não anota
        antes = len(self.caderno.notas(slug))
        self.assertEqual(self.falar(slug, "claude", "De novo", conversa_id=visto["id"], anotar=True)["mensagens"][-1]["guardadas"], [])
        self.assertEqual(len(self.caderno.notas(slug)), antes)

    def test_claude_e_chatgpt_em_conjunto(self):
        slug, _ = self.loja()
        ultima = self.falar(slug, "juntas", "Como cobrar o cliente?", quais=["claude", "chatgpt"], junta="chatgpt")["mensagens"][-1]
        self.assertEqual((ultima["quem"], ultima["junta"], [p["erro"] for p in ultima["partes"]]), ("juntas", "chatgpt", ["", ""]))
        self.assertRegex(self.recebeu("codex")["texto"], r"IA-\d\n<resposta-\w+>\nVamos usar Pix ✅")

    def test_pergunta_curta_usa_o_assunto_da_anterior(self):
        slug, notas = self.loja()
        visto = self.falar(slug, "claude", "Como cobrar o cliente?")
        visto = self.falar(slug, "claude", "E depois?", conversa_id=visto["id"])
        self.assertIn(notas[0]["id"], visto["mensagens"][2]["notas"])

    def test_limite_acabou_e_a_outra_responde_a_mesma_pergunta(self):
        slug, _ = self.loja()
        self.modo("claude", "limite")
        visto = self.falar(slug, "claude", "Como cobrar?")
        self.assertIn("limite", visto["andamento"]["erro"])
        self.assertEqual(len(visto["mensagens"]), 1)
        visto = self.falar(slug, "chatgpt", conversa_id=visto["id"], repetir=True)
        self.assertEqual([m["quem"] for m in visto["mensagens"]], ["eu", "chatgpt"])
        with self.assertRaises(ValueError):
            self.conversas.enviar(slug, "chatgpt", conversa_id=visto["id"], repetir=True)

    def test_parar_guarda_o_que_chegou(self):
        slug, _ = self.loja()
        self.modo("claude", "lento")
        aberta = self.conversas.enviar(slug, "claude", "oi")["id"]
        self.esperar(slug, aberta, lambda v: v["andamento"]["texto"])
        with self.assertRaises(Ocupada):
            self.conversas.enviar(slug, "chatgpt", "outra", conversa_id=aberta)
        self.conversas.parar(slug, aberta)
        ultima = self.esperar(slug, aberta)["mensagens"][-1]
        self.assertEqual((ultima["quem"], ultima["texto"], ultima["parada"]), ("claude", "Vamos usar", True))

    def test_conversa_grande_perde_o_comeco(self):
        slug, _ = self.loja()
        antes = [{"quem": "eu" if i % 2 == 0 else "claude", "texto": f"fala {i} " + "x" * 5000} for i in range(20)]
        texto, _ = self.conversas.preparar(slug, "e agora?", antes)
        self.assertIn("fala 19 ", texto)
        self.assertNotIn("fala 0 ", texto)
        self.assertIn("ficou de fora", texto)
        self.assertLess(len(texto), conversa.MAX_CONVERSA + 3000)
        texto, _ = self.conversas.preparar(slug, "e agora?", [{"quem": "claude", "texto": "a" * 90_000 + "fim da fala"}])
        self.assertIn("fim da fala", texto)

    def test_senha_nao_sai_e_conversa_nao_vira_anotacao(self):
        slug, notas = self.loja()
        self.falar(slug, "claude", "minha senha: abacaxi123, como cobrar?")
        self.assertNotIn("abacaxi123", self.recebeu("claude")["texto"])
        self.assertEqual(len(self.caderno.notas(slug)), len(notas))
        outro = self.caderno.criar_projeto("Outro")["slug"]
        self.assertEqual(self.conversas.lista(outro), [])
        with self.assertRaises(KeyError):
            self.conversas.ver(outro, self.conversas.lista(slug)[0]["id"])

    def test_pedidos_invalidos(self):
        slug, _ = self.loja()
        for ia, dados in (("inventada", {"texto": "oi"}), ("claude", {"texto": " "}), ("claude", {"conferir": True}), ("claude", {"repetir": True})):
            with self.assertRaises(ValueError):
                self.conversas.enviar(slug, ia, **dados)
        self.assertEqual(self.conversas.lista(slug), [])


class RotasConversaTest(Servidor):
    def test_rotas_da_conversa(self):
        vazia = Path(self.pasta) / "vazia"
        with mock.patch.object(conexoes, "_pastas", lambda: str(vazia)):
            self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})
            ias = json.loads(self.pedir("GET", "/api/caderno/ias")[1])["ias"]
            self.assertEqual([(i["chave"], i["estado"]) for i in ias if i["ligada"]], [("claude", "instalar"), ("chatgpt", "instalar"), ("openrouter", "chave")])
            self.assertEqual(self.pedir("POST", "/api/caderno/entrar", {"ia": "claude"})[0], 409)
            self.assertEqual(self.pedir("POST", "/api/caderno/entrar", {"ia": "rm"})[0], 400)
            self.assertEqual(self.pedir("POST", "/api/caderno/entrar", {"ia": "claude"}, Origin="http://site.mau")[0], 403)
            status, corpo = self.pedir("POST", "/api/caderno/perguntar", {"projeto": "loja", "ia": "claude", "texto": "oi"})
            self.assertEqual(status, 200)
            aberta = json.loads(corpo)["id"]
            for _ in range(200):
                visto = json.loads(self.pedir("GET", f"/api/caderno/ver?projeto=loja&id={aberta}")[1])
                if visto["andamento"]["fim"]:
                    break
                time.sleep(0.025)
            self.assertIn("não está instalado", visto["andamento"]["erro"])
            self.assertEqual(json.loads(self.pedir("GET", "/api/caderno/conversas?projeto=loja")[1])["conversas"][0]["titulo"], "oi")
            self.assertEqual(self.pedir("GET", "/api/caderno/ver?projeto=loja&id=nada")[0], 404)


if __name__ == "__main__":
    unittest.main()
