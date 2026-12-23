"""A biblioteca de skills: o guia escolhido chega em toda IA, e só no projeto em que foi ligado."""
from __future__ import annotations

import json
import re
import threading
import time
import unittest
from unittest import mock

from test_caderno import Base, Servidor

from agent import skills
from agent.conversa import Conversas
from agent.ias import Ias
from agent.obra import ATIVA, Obras

GUIA = '<guia nome="Código seguro">'


class BibliotecaTest(unittest.TestCase):
    def test_todo_guia_tem_texto_origem_e_licenca(self):
        tudo = skills.biblioteca()
        self.assertEqual({p.stem for p in skills.PASTA.glob("*.md")}, set(tudo["skills"]))
        licencas = (skills.PASTA / "LICENCAS.txt").read_text(encoding="utf-8")
        for s in tudo["skills"].values():
            self.assertGreater(len(skills.texto_de(s["id"])), 800, s["id"])
            self.assertIn(s["grupo"], tudo["grupos"])
            if s["autor"] == "NEXUS":
                continue
            # A versão fica presa no commit: o texto que foi lido é o texto que vai para a IA.
            repo = re.fullmatch(r"https://github\.com/([\w-]+/[\w-]+)/blob/[0-9a-f]{10}/.+", s["fonte"])
            self.assertTrue(repo, s["fonte"])
            self.assertIn(f"https://github.com/{repo[1]} ({s['licenca']})", licencas)
        self.assertEqual({s["grupo"] for s in tudo["skills"].values()}, set(tudo["grupos"]))
        self.assertIn("TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION", licencas)


class ChegaNaIaTest(Base):
    def setUp(self):
        super().setUp()
        self.ias = Ias(self.dados)
        self.conversas = Conversas(self.caderno, {}, threading.Lock(), self.ias)
        self.slug, _ = self.loja()
        self.recebeu = []
        for ia in ("gemini", "deepseek", "qwen"):
            mock.patch.object(self.ias.pegar(ia), "perguntar", self.falsa(ia)).start()
        self.addCleanup(mock.patch.stopall)
        self.caderno.skills.ligar(self.slug, ["security-and-hardening"])

    def falsa(self, ia):
        def perguntar(texto, resposta):
            self.recebeu.append(texto)
            if "## Você planeja" in texto:
                resposta.texto = json.dumps({"resumo": "x", "combinado": "", "partes": [
                    {"id": str(i), "titulo": f"P{i}", "fazer": "x", "arquivos": [f"{i}.txt"], "depende": []} for i in (1, 2)]})
            elif "## Como entregar" in texto:
                marca, nomes = re.search(r"^<<<(arq-\w+) ", texto, re.M)[1], re.search(r"exatamente estes arquivos: (.+)", texto)[1].split(", ")
                resposta.texto = "\n".join(f"<<<{marca} {n}\noi\n{marca}>>>" for n in nomes)
            else:
                resposta.texto = '{"problemas": []}'
        return perguntar

    def esperar(self, pronto):
        fim = time.monotonic() + 10
        while not pronto():
            self.assertLess(time.monotonic(), fim)
            time.sleep(0.02)

    def test_uma_ia_e_em_conjunto(self):
        for mais in ({"quem": "gemini"}, {"quem": "juntas", "quais": ["gemini", "qwen"]}):
            self.recebeu.clear()
            conversa = self.conversas.enviar(self.slug, texto="Crie a rota de login", **mais)["id"]
            self.esperar(lambda c=conversa: self.conversas.ver(self.slug, c)["andamento"]["fim"])
            self.assertTrue(self.recebeu)
            for texto in self.recebeu:
                self.assertEqual(texto.count(GUIA), 1)
                self.assertLess(texto.index(GUIA), texto.index("## O que eu quero agora"))  # o pedido fica por último e vale mais
            self.assertEqual(self.conversas.mensagens(self.slug, conversa)[0]["skills"], ["Código seguro"])

    def test_construir_leva_em_todas_as_etapas(self):
        obras = Obras(self.dados / "obras", self.ias)
        obras.planejar(self.conversas, self.slug, "Site", ["gemini", "qwen"])
        self.esperar(lambda: obras.ver(self.slug)["estado"] not in ATIVA)
        obras.construir(self.slug)
        self.esperar(lambda: obras.ver(self.slug)["estado"] not in ATIVA)
        self.assertEqual(obras.ver(self.slug)["estado"], "pronta")
        self.assertEqual([t.count(GUIA) for t in self.recebeu], [1] * 4)  # plano, duas partes e revisão

    def test_copiar_e_colar(self):
        junto = self.caderno.montar(self.slug, "Crie a rota de login")
        self.assertIn(GUIA, junto["texto"])
        self.assertLessEqual(junto["tokens"], junto["tokens_tudo"])
        self.caderno.skills.ligar(self.slug, [])
        self.assertNotIn("guia", self.caderno.montar(self.slug, "Crie a rota de login")["texto"])

    def test_uma_que_saiu_da_biblioteca_nao_quebra(self):
        for conteudo in ('{"loja-da-ana": ["nao-existe", 3, "code-review"]}', '{"loja-da-ana": 5}', "[]", "quebrado"):
            self.caderno.skills.arquivo.write_text(conteudo.replace("loja-da-ana", self.slug))
            self.assertIn(self.caderno.skills.de(self.slug), ([], ["code-review"]))


class RotasSkillsTest(Servidor):
    def test_rotas(self):
        for nome in ("Loja", "Outro"):
            self.pedir("POST", "/api/caderno/projetos", {"nome": nome})

        def ligar(ids, projeto="loja"):
            return self.pedir("POST", "/api/caderno/skills", {"projeto": projeto, "ids": ids})[0]

        def ligadas(projeto):
            return json.loads(self.pedir("GET", f"/api/caderno/skills?projeto={projeto}")[1])["ligadas"]
        self.assertEqual(ligar(["tdd", "code-review", "tdd"]), 200)
        self.assertEqual((ligadas("loja"), ligadas("outro")), (["tdd", "code-review"], []))
        todas = list(skills.biblioteca()["skills"])
        self.assertEqual([ligar(todas[:5]), ligar(["../../etc/passwd"]), ligar("tdd"), ligar([1]), ligar(["tdd"], "nada")], [400, 404, 400, 400, 404])
        self.assertEqual(ligadas("loja"), ["tdd", "code-review"])
        self.assertIn("Test-Driven", self.pedir("GET", "/api/caderno/skill?id=tdd")[1])
        for ruim in ("../biblioteca", "LICENCAS", "", "%2e%2e/x"):
            self.assertEqual(self.pedir("GET", "/api/caderno/skill?id=" + ruim)[0], 404)
        self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "loja"})
        self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})
        self.assertEqual(ligadas("loja"), [])


if __name__ == "__main__":
    unittest.main()
