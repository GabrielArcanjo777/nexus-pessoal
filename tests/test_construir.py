"""Várias IAs construindo um projeto só. As IAs aqui são de mentira; as regras são as de verdade."""
from __future__ import annotations

import http.client
import io
import json
import re
import threading
import time
import unittest
import urllib.parse
import zipfile
from unittest import mock

from test_caderno import Base, Servidor

from agent import caderno_web
from agent.conexoes import Falha
from agent.conversa import Conversas, Ocupada
from agent.ias import Ias
from agent.previa import pagina_de
from agent.obra import _PREGUICA, Obras, caminho_bom, conferir_arquivos, ler_arquivos, ler_plano

PLANO = {"resumo": "Site da loja", "combinado": "A classe do botão é .comprar", "partes": [
    {"id": "1", "titulo": "Página", "fazer": "A página", "arquivos": ["index.html", "README.md"], "depende": []},
    {"id": "2", "titulo": "Estilo", "fazer": "As cores", "arquivos": ["css/site.css"], "depende": []},
    {"id": "3", "titulo": "Pedido", "fazer": "O carrinho", "arquivos": ["js/pedido.js"], "depende": ["1"]}]}
FEITOS = {"index.html": '<link rel="stylesheet" href="css/site.css"><script src="js/pedido.js"></script>\n', "README.md": "Abra o index.html.\n",
          "css/site.css": ".comprar { color: pink; }\n", "js/pedido.js": "const total = 1;\n"}


def entregar(texto, arquivos):
    marca = re.search(r"^<<<(arq-\w+) ", texto, re.M)[1]
    return "Pronto!\n" + "\n".join(f"<<<{marca} {n}\n{t}{marca}>>>" for n, t in arquivos.items())


def pedidos_de(texto):
    return re.search(r"exatamente estes arquivos: (.+)", texto)[1].split(", ")


class RegrasTest(unittest.TestCase):
    def plano(self, **trocar):
        partes = [dict(p) for p in PLANO["partes"]]
        for campo, valor in trocar.items():
            partes[1][campo] = valor
        return ler_plano("Aqui está:\n```json\n" + json.dumps({**PLANO, "partes": partes}) + "\n```")

    def test_um_arquivo_nunca_tem_duas_donas(self):
        self.assertEqual([p["arquivos"] for p in self.plano()["partes"]], [["index.html", "README.md"], ["css/site.css"], ["js/pedido.js"]])
        for repetido in ("index.html", "INDEX.html", "./index.html"):
            with self.assertRaisesRegex(ValueError, "uma parte só"):
                self.plano(arquivos=[repetido])

    def test_plano_que_nao_fecha(self):
        for trocar, frase in (({"depende": ["9"]}, "não existe"), ({"depende": ["2"]}, "círculo"), ({"arquivos": []}, "precisa de"), ({"id": "1"}, "mesmo id"),
                              ({"arquivos": ["index.html/x.js"]}, "arquivo e como pasta"), ({"arquivos": [f"a{i}.txt" for i in range(50)]}, "limite")):
            with self.assertRaisesRegex(ValueError, frase):
                self.plano(**trocar)
        for ruim in ("", "não sei", "[1]", "{", '{"partes": []}', '{"partes": ["x"]}', "{" * 5000):
            with self.assertRaises(ValueError):
                ler_plano(ruim)

    def test_caminho_nao_sai_da_pasta(self):
        for ruim in ("../fora.txt", "a/../../b", "/etc/passwd", "C:/x.txt", "C:\\x", "..\\x", "a//b", ".git/hooks/pre-commit", ".env", "conf/.env.local", "con.txt", "a/NUL", "x.", "", "a\nb", "a:b"):
            with self.assertRaises(ValueError, msg=ruim):
                caminho_bom(ruim)
        for bom in ("index.html", "src\\app.js", "./a/b c.md", "página.html", ".gitignore", ".env.example", "app/[id]/page.tsx"):
            self.assertTrue(caminho_bom(bom))

    def test_le_os_arquivos_e_nao_se_confunde_com_o_conteudo(self):
        texto = "oi\n<<<arq-aa a.md\nusa <<<arq-bb x\nfalso\narq-bb>>>\narq-aa>>>\n<<<arq-aa `b.js`\r\n```js\r\nlet x = 1;\r\n```\r\narq-aa>>>\n<<<arq-aa cortado.js\nlet y"
        self.assertEqual(ler_arquivos(texto, "arq-aa"), {"a.md": "usa <<<arq-bb x\nfalso\narq-bb>>>\n", "b.js": "let x = 1;\n"})

    def test_confere_sem_executar(self):
        self.assertEqual(conferir_arquivos(FEITOS), [])
        ruins = {"a.html": '<img src="sumiu.png"><a href="https://x.com/a.png"><a href="/admin"><a href="#x"><img src="{{ foto }}.png"><script src="/app.js"></script>', "public/app.js": "import './outro'; import './mod.js'",
                 "public/mod.ts": "1", "b.py": "def x(:\n", "c.json": "{a}", "d.md": " ", "p/__init__.py": "", "e.css": "a{background:url(../../fora.png)}"}
        achados = {(p["arquivo"], p["o_que"].split(",")[0][:22]) for p in conferir_arquivos(ruins)}
        self.assertEqual({a for a, _ in achados}, {"a.html", "public/app.js", "b.py", "c.json", "d.md", "e.css"})
        self.assertEqual(len(achados), 6)


    def test_nome_que_um_usa_e_o_outro_nao_tem(self):
        pagina = '<div id="carrinho" class="lista"></div>'
        certo = {"i.html": pagina, "a.js": 'document.getElementById("carrinho"); document.querySelectorAll(".lista"); document.querySelector("#novo"); el.id = "novo"; document.querySelector(".a .b")',
                 "loja.py": "from pedidos import total, Item as I\nfrom flask import Flask\n", "pedidos.py": "total = 1\nclass Item: pass\n"}
        self.assertEqual(conferir_arquivos(certo), [])
        errado = conferir_arquivos({**certo, "a.js": 'document.getElementById("cart"); document.querySelector(".list")', "loja.py": "from pedidos import soma\n"})
        self.assertEqual([p["o_que"].split()[1] for p in errado], ["#cart".lstrip("#"), ".list", "soma"])

    def test_percebe_arquivo_resumido(self):
        for resumido in ("// ... resto do código continua igual", "# ... rest of the code unchanged", "<!-- mesmo código de antes -->", "/* ... existing code ... */", "// O restante do arquivo permanece igual", "[resto do arquivo igual]"):
            self.assertTrue(_PREGUICA.search("let a = 1;\n" + resumido + "\n"), resumido)
        for normal in ("// soma o resto da divisão", "const resto = a % b;", "O resto você paga na entrega.", "# mesmo dia", "return { ...resto, codigo };", "Cobre o restante aqui na loja, no mesmo dia do pedido de bolo e doces."):
            self.assertFalse(_PREGUICA.search(normal), normal)


class ConstruirTest(Base):
    def setUp(self):
        super().setUp()
        self.ias = Ias(self.dados)
        self.obras = Obras(self.dados / "obras", self.ias)
        self.conversas = Conversas(self.caderno, {}, threading.Lock(), self.ias)
        self.slug, _ = self.loja()
        self.recebeu, self.faz = [], {}
        for ia in ("gemini", "deepseek", "qwen"):
            mock.patch.object(self.ias.pegar(ia), "perguntar", self.falsa(ia)).start()
        self.addCleanup(mock.patch.stopall)
        self.plano, self.revisao, self.feitos = [PLANO], [[]], dict(FEITOS)

    def falsa(self, ia):
        def perguntar(texto, resposta):
            etapa = "planejar" if "## Você planeja" in texto else "revisar" if "## Os arquivos prontos" in texto else "consertar" if "## O que consertar" in texto else "construir"
            self.recebeu.append((ia, etapa, texto))
            if fazer := self.faz.get((ia, etapa)) or self.faz.get(etapa):
                saida = fazer(texto, resposta)
                if isinstance(saida, Exception):
                    raise saida
            elif etapa == "planejar":
                p = self.plano.pop(0) if len(self.plano) > 1 else self.plano[0]
                saida = p if isinstance(p, str) else json.dumps(p)
            elif etapa == "revisar":
                saida = json.dumps({"problemas": self.revisao.pop(0) if len(self.revisao) > 1 else self.revisao[0]})
            else:
                saida = entregar(texto, {n: self.feitos[n] for n in pedidos_de(texto)})
            resposta.texto, resposta.completa = saida, True
            return resposta
        return perguntar

    def esperar(self, *estados, obras=None):
        for _ in range(600):
            obra = (obras or self.obras).ver(self.slug)
            if obra["estado"] in estados:
                return obra
            time.sleep(0.01)
        self.fail(f"Parou em {obra['estado']}: {obra['erro']}")

    def planejar(self, pedido="Site para vender bolo", quais=("gemini", "deepseek", "qwen"), **mais):
        self.obras.planejar(self.conversas, self.slug, pedido, list(quais), **mais)
        return self.esperar("plano", "falhou")

    def construir(self, *estados):
        self.obras.construir(self.slug)
        return self.esperar(*(estados or ("pronta", "parada", "falhou")))

    def quantas(self, etapa):
        return sum(e == etapa for _, e, _ in self.recebeu)

    def test_do_pedido_ao_projeto_pronto(self):
        obra = self.planejar(junta="qwen")
        self.assertEqual((obra["estado"], self.recebeu[0][0], obra["arquivos"]), ("plano", "qwen", []))
        self.assertEqual(self.quantas("construir"), 0)  # nada começa sem a pessoa aprovar
        obra = self.construir()
        self.assertEqual((obra["estado"], obra["problemas"], obra["erro"]), ("pronta", [], ""))
        self.assertEqual({a["caminho"] for a in obra["arquivos"]}, set(FEITOS))
        self.assertEqual(self.obras.arquivo(self.slug, "css/site.css")["texto"], FEITOS["css/site.css"])
        for _, etapa, texto in self.recebeu:
            self.assertIn("50% de sinal", texto, etapa)
            if etapa == "construir":
                self.assertIn("A classe do botão é .comprar", texto)
        carrinho = next(x for _, e, x in self.recebeu if e == "construir" and "Sua parte: Pedido" in x)
        self.assertIn("### index.html\n" + FEITOS["index.html"].strip(), carrinho)  # dependia da página pronta
        self.assertNotIn("### css/site.css", carrinho)
        with zipfile.ZipFile(io.BytesIO(self.obras.zip(self.slug))) as pacote:
            self.assertEqual({n.removeprefix(self.slug + "/") for n in pacote.namelist()}, set(FEITOS))

    def test_constroem_ao_mesmo_tempo_e_cada_uma_uma_parte(self):
        encontro = threading.Barrier(2, timeout=5)

        def junto(texto, _r):
            if "Sua parte: Pedido" not in texto:
                encontro.wait()
            return entregar(texto, {n: FEITOS[n] for n in pedidos_de(texto)})
        self.faz["construir"] = junto
        self.planejar()
        obra = self.construir()
        self.assertEqual(obra["estado"], "pronta")
        self.assertNotEqual(obra["partes"][0]["quem"], obra["partes"][1]["quem"])

    def test_arquivo_dos_outros_e_recusado(self):
        self.faz["construir"] = lambda texto, _r: entregar(texto, {**{n: FEITOS[n] for n in pedidos_de(texto)}, **({"index.html": "INVASÃO", "extra.js": "x", "../fora.txt": "x"} if "index.html" not in pedidos_de(texto) else {})})
        self.planejar()
        obra = self.construir()
        self.assertEqual({a["caminho"] for a in obra["arquivos"]}, set(FEITOS))
        self.assertEqual(self.obras.arquivo(self.slug, "index.html")["texto"], FEITOS["index.html"])
        self.assertFalse(list(self.pasta.rglob("fora.txt")))

    def test_plano_errado_volta_e_depois_passa_para_outra(self):
        torto = json.loads(json.dumps(PLANO))
        torto["partes"][1]["arquivos"] = ["index.html"]
        self.plano = [torto, PLANO]
        self.assertEqual(self.planejar(junta="gemini")["estado"], "plano")
        self.assertIn("uma parte só", self.recebeu[1][2])
        self.recebeu.clear()
        self.plano = ["não entendi", "não entendi", PLANO]
        self.planejar(junta="gemini")
        self.assertNotEqual(self.recebeu[2][0], "gemini")
        self.plano = ["nada"]
        obra = self.planejar()
        self.assertEqual((obra["estado"], obra["partes"]), ("falhou", []))
        self.assertIn("JSON", obra["erro"])

    def test_ia_que_cai_passa_a_parte_para_outra(self):
        self.faz[("gemini", "construir")] = lambda *_: Falha("O limite do Gemini acabou.")
        self.planejar()
        obra = self.construir()
        self.assertEqual(obra["estado"], "pronta")
        self.assertNotIn("gemini", {p["quem"] for p in obra["partes"]})
        self.assertEqual({a["caminho"] for a in obra["arquivos"]}, set(FEITOS))

    def test_todas_caem_e_da_para_continuar_sem_refazer(self):
        self.faz["construir"] = lambda texto, _r: Falha("Acabou o crédito.") if "Sua parte: Pedido" in texto else entregar(texto, {n: FEITOS[n] for n in pedidos_de(texto)})
        self.planejar()
        obra = self.construir()
        self.assertEqual((obra["estado"], [p["estado"] for p in obra["partes"]]), ("parada", ["pronta", "pronta", "espera"]))
        self.assertIn("Acabou o crédito", obra["erro"])
        self.recebeu.clear()
        self.faz = {(ia, "construir"): lambda *_: Falha("Acabou o crédito.") for ia in ("gemini", "deepseek")}
        with self.assertRaises(ValueError):
            self.obras.construir(self.slug, ["qwen"])
        self.obras.construir(self.slug, ["qwen", "gemini"], "qwen")  # dá para continuar com outras IAs
        obra = self.esperar("pronta", "parada")
        self.assertEqual((obra["estado"], obra["chefe"], obra["partes"][2]["quem"]), ("pronta", "qwen", "qwen"))
        self.assertNotIn("deepseek", {ia for ia, _, _ in self.recebeu})
        self.assertLessEqual(self.quantas("construir"), 2)

    def test_o_que_nao_encaixa_volta_para_a_dona(self):
        self.feitos["index.html"] = '<script src="js/carrinho.js"></script>'
        self.revisao = [[{"arquivo": "css/site.css", "o_que": "A classe certa é .comprar"}, {"arquivo": "inventado.js", "o_que": "x"}]]
        self.faz["consertar"] = lambda texto, _r: entregar(texto, {n: FEITOS[n] for n in pedidos_de(texto)})
        self.planejar()
        obra = self.construir()
        self.assertEqual((obra["estado"], obra["problemas"]), ("pronta", []))
        consertos = [x for _, e, x in self.recebeu if e == "consertar"]
        self.assertEqual(sorted(pedidos_de(x) for x in consertos), [["css/site.css"], ["index.html"]])
        self.assertIn("carrinho.js", next(x for x in consertos if pedidos_de(x) == ["index.html"]))

    def test_problema_que_sobra_aparece(self):
        self.feitos["index.html"] = '<script src="js/carrinho.js"></script>'
        self.planejar()
        obra = self.construir()
        self.assertEqual((obra["estado"], [p["arquivo"] for p in obra["problemas"]]), ("pronta", ["index.html"]))
        self.faz["consertar"] = lambda *_: Falha("limite")
        self.planejar(do_zero=True)
        obra = self.construir()
        self.assertEqual((obra["estado"], {p["estado"] for p in obra["partes"]}), ("pronta", {"pronta"}))
        self.assertIn("limite", obra["erro"])
        self.assertTrue(obra["problemas"])

    def test_mudanca_continua_do_que_existe_e_guarda_a_versao_antiga(self):
        self.planejar()
        self.construir()
        self.plano = [{"resumo": "Rosa", "combinado": "", "partes": [{"id": "1", "titulo": "Cor", "fazer": "Rosa", "arquivos": ["CSS/site.css"], "depende": []}]}]
        self.feitos["css/site.css"] = ".comprar { color: red; }\n"
        self.recebeu.clear()
        self.planejar("Deixa o botão vermelho")
        self.assertIn("### js/pedido.js", self.recebeu[0][2])
        obra = self.construir()
        self.assertEqual((obra["versao"], {a["caminho"] for a in obra["arquivos"]}), (2, set(FEITOS)))
        self.assertIn("red", self.obras.arquivo(self.slug, "css/site.css")["texto"])
        self.assertIn("pink", (self.dados / "obras" / self.slug / "v1" / "arquivos" / "css" / "site.css").read_text())

    def test_foto_da_pessoa_fica_e_pasta_de_ferramenta_nao(self):
        self.planejar()
        self.construir()
        foto, pasta = bytes(range(256)) * 40, self.obras.pasta(self.slug)
        (pasta / "foto.png").write_bytes(foto)
        (pasta / "node_modules" / "a").mkdir(parents=True)
        (pasta / "node_modules" / "a" / "i.js").write_text("x")
        self.feitos["index.html"] = FEITOS["index.html"] + '<img src="foto.png">\n'
        self.recebeu.clear()
        self.planejar("Põe a foto")
        self.assertIn("não são texto: foto.png", self.recebeu[0][2])
        self.assertNotIn("\ufffd", self.recebeu[0][2])
        obra = self.construir()
        self.assertEqual((obra["problemas"], {a["caminho"] for a in obra["arquivos"]}), ([], {*FEITOS, "foto.png"}))
        with zipfile.ZipFile(io.BytesIO(self.obras.zip(self.slug))) as pacote:
            self.assertEqual(pacote.read(f"{self.slug}/foto.png"), foto)
        self.assertIn("não é de texto", self.obras.arquivo(self.slug, "foto.png")["texto"])

    def test_arquivo_resumido_volta(self):
        def resume(texto, _r):
            inteiro = "Escreva o arquivo inteiro" in texto
            return entregar(texto, {n: FEITOS[n] if inteiro or n != "js/pedido.js" else "const a = 1;\n// ... resto do código continua igual\n" for n in pedidos_de(texto)})
        self.faz["construir"] = resume
        self.planejar()
        self.assertEqual(self.construir()["estado"], "pronta")
        self.assertEqual(self.obras.arquivo(self.slug, "js/pedido.js")["texto"], FEITOS["js/pedido.js"])

    def test_resposta_que_nao_cabe_vem_aos_poucos(self):
        muitos = {f"a{i}.txt": f"texto {i}\n" for i in range(7)}
        self.plano = [{"resumo": "", "combinado": "", "partes": [{"id": "1", "titulo": "T", "fazer": "f", "arquivos": list(muitos), "depende": []}]}]
        self.faz["construir"] = lambda texto, _r: entregar(texto, {n: muitos[n] for n in pedidos_de(texto)[:2]})
        self.planejar()
        self.assertEqual({a["caminho"] for a in self.construir()["arquivos"]}, set(muitos))
        self.assertEqual(self.quantas("construir"), 4)

    def test_conserto_que_piora_e_desfeito(self):
        self.revisao = [[{"arquivo": "index.html", "o_que": "x"}]]
        self.faz["consertar"] = lambda texto, _r: entregar(texto, {n: '<script src="nada.js"></script>' for n in pedidos_de(texto)})
        self.planejar()
        self.assertEqual(self.construir()["problemas"], [])
        self.assertEqual(self.obras.arquivo(self.slug, "index.html")["texto"], FEITOS["index.html"])

    def test_parar_fechar_e_continuar(self):
        def presa(_texto, resposta):
            solta = threading.Event()
            resposta.cancelar = solta.set
            if not resposta.parada:
                solta.wait(10)
            return ""
        self.faz["construir"] = presa
        self.planejar()
        self.obras.construir(self.slug)
        time.sleep(0.15)
        with self.assertRaises(Ocupada):
            self.obras.planejar(self.conversas, self.slug, "outro", ["gemini", "qwen"])
        self.obras.parar(self.slug)
        obra = self.esperar("parada")
        self.assertEqual({p["estado"] for p in obra["partes"]}, {"espera"})
        self.faz.clear()
        # O NEXUS fechou no meio: outro programa abre o mesmo projeto e continua.
        self.obras.andando[self.slug]["estado"] = "construindo"
        self.obras._salvar(self.slug, self.obras.andando[self.slug])
        self.obras = Obras(self.dados / "obras", self.ias)
        self.assertEqual(self.obras.ver(self.slug)["estado"], "parada")
        self.assertEqual(self.construir()["estado"], "pronta")

    def test_pedidos_invalidos_e_segredo(self):
        for pedido, quais in (("", ["gemini", "qwen"]), ("x", ["gemini"]), ("x", ["gemini", "nada"]), ("x" * 70_000, ["gemini", "qwen"])):
            with self.assertRaises(ValueError):
                self.obras.planejar(self.conversas, self.slug, pedido, quais)
        with self.assertRaises(ValueError):
            self.obras.construir(self.slug)
        self.planejar("Site com senha: abacaxi123")
        for arquivo in (self.dados / "obras").rglob("*.json"):
            self.assertNotIn("abacaxi123", arquivo.read_text(encoding="utf-8"))
        self.assertNotIn("abacaxi123", self.recebeu[0][2])


class RotasConstruirTest(Servidor):
    def buscar(self, endereco, **cabecalhos):
        partes = urllib.parse.urlparse(endereco)
        conexao = http.client.HTTPConnection("127.0.0.1", partes.port, timeout=10)
        try:
            conexao.request("GET", partes.path, headers={"Host": partes.netloc, **cabecalhos})
            resposta = conexao.getresponse()
            return resposta.status, resposta.getheader("Content-Type"), resposta.read(), resposta.getheader("Content-Security-Policy")
        finally:
            conexao.close()

    def test_previa_roda_separada(self):
        self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})
        self.assertEqual(self.pedir("POST", "/api/caderno/obra-previa", {"projeto": "loja"})[0], 404)
        pasta = self.dados / "obras" / "loja" / "v1"
        (pasta / "arquivos" / "js").mkdir(parents=True)
        (pasta / "arquivos" / "index.html").write_text("<!doctype html>\n<html><head><title>Pão</title></head></html>", encoding="utf-8", newline="\n")
        (pasta / "arquivos" / "js" / "a.js").write_text("const a = 1;")
        (pasta / "obra.json").write_text(json.dumps({"versao": 1, "estado": "pronta", "partes": [], "contexto": "segredo", "resumo": "", "pedido": "x", "problemas": [], "fora": {}, "erro": ""}))
        self.assertEqual(json.loads(self.pedir("GET", "/api/caderno/obra?projeto=loja")[1])["obra"]["pagina"], "index.html")
        endereco = json.loads(self.pedir("POST", "/api/caderno/obra-previa", {"projeto": "loja"})[1])["endereco"]
        self.assertNotIn(f":{self.servidor.server_port}/", endereco)
        self.assertEqual(json.loads(self.pedir("POST", "/api/caderno/obra-previa", {"projeto": "loja"})[1])["endereco"], endereco)
        status, tipo, corpo, regras = self.buscar(endereco)
        self.assertEqual((status, tipo), (200, "text/html; charset=utf-8"))
        self.assertTrue(corpo.startswith(b"<!doctype html>\n<html><head><script>"))
        self.assertIn("Pão", corpo.decode())
        # Do site construído não dá para chamar outra porta deste computador, nem a do NEXUS.
        self.assertIn("default-src 'self' https:", regras)
        self.assertNotIn("connect-src", regras)
        raiz = endereco.rsplit("/", 1)[0]
        self.assertEqual(self.buscar(raiz + "/js/a.js")[1], "text/javascript; charset=utf-8")
        for fora in ("/../obra.json", "/%2e%2e/obra.json", "/..%2fobra.json", "/obra.json", "/nada.js", "//etc/passwd"):
            self.assertEqual(self.buscar(raiz + fora)[0], 404, fora)
        self.assertEqual(self.buscar(endereco, Host="site.mau")[0], 403)
        self.assertIn("frame-src http://127.0.0.1:*", self.cabecalho("/", "Content-Security-Policy"))
        self.assertNotIn("frame-src", self.cabecalho("/painel", "Content-Security-Policy"))
        self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "loja"})
        with self.assertRaises(OSError):
            self.buscar(endereco)

    def cabecalho(self, caminho, nome):
        conexao = http.client.HTTPConnection("127.0.0.1", self.servidor.server_port, timeout=10)
        try:
            conexao.request("GET", caminho, headers={"Host": self.casa})
            return conexao.getresponse().getheader(nome)
        finally:
            conexao.close()

    def test_pagina_que_abre(self):
        self.assertEqual(pagina_de({"b.html": "", "site/index.html": "", "index.html": ""}), "index.html")
        self.assertEqual(pagina_de({"site/index.html": "", "sobre.html": ""}), "site/index.html")
        self.assertIsNone(pagina_de({"app.py": ""}))
        self.assertIsNone(pagina_de({"index.html": '<script type="module" src="/src/main.tsx"></script>'}))

    def test_apagar_projeto(self):
        def ver(rota):
            return json.loads(self.pedir("GET", "/api/caderno/" + rota)[1])
        for nome in ("Loja", "Loja 2"):
            self.pedir("POST", "/api/caderno/projetos", {"nome": nome, "sobre": "Bolo"})
            self.pedir("POST", "/api/caderno/guardar", {"projeto": nome.lower().replace(" ", "-"), "tipo": "decisao", "texto": f"Sinal de 50% da {nome}."})
        # Uma construção andando, com uma IA que só para quando mandam.
        def lenta(_, texto, resposta):
            parou = threading.Event()
            resposta.cancelar = parou.set
            parou.wait(20)
        with mock.patch("agent.ias.PorApi.perguntar", lenta):
            obra = self.pedir("POST", "/api/caderno/obra-planejar", {"projeto": "loja", "texto": "Site", "quais": ["gemini", "deepseek"]})
            self.assertEqual(obra[0], 200, obra)
            (self.dados / "obras" / "loja" / "v1" / "arquivos" / "a.txt").write_text("oi")
            self.assertEqual(self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "loja"}), (200, '{"ok": true}'))
        self.assertEqual([p["slug"] for p in ver("projetos")["projetos"]], ["loja-2"])
        self.assertEqual(len(ver("notas?projeto=loja-2")["notas"]), 1)  # nome parecido não vai junto
        self.assertEqual(ver("notas?projeto=loja")["notas"], [])
        self.assertFalse((self.dados / "obras" / "loja").exists())
        self.assertEqual([p.read_text() for p in (self.dados / "lixeira").rglob("a.txt")], ["oi"])
        self.assertEqual(self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "loja"})[0], 404)
        self.assertEqual(self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "../x"})[0], 404)
        for _ in range(2):  # o mesmo nome pode voltar, e começa vazio
            self.assertEqual(self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja", "sobre": "Outra coisa"})[0], 200)
            novo = next(p for p in ver("projetos")["projetos"] if p["slug"] == "loja")
            self.assertEqual((novo["sobre"], novo["notas"]), ("Outra coisa", 0))
            self.assertEqual((ver("notas?projeto=loja")["notas"], ver("conversas?projeto=loja")["conversas"], ver("obra?projeto=loja")["obra"]), ([], [], None))
            self.assertEqual(self.pedir("POST", "/api/caderno/apagar-projeto", {"projeto": "loja"})[0], 200)

    def test_rotas(self):
        self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})
        self.assertEqual(json.loads(self.pedir("GET", "/api/caderno/obra?projeto=loja")[1]), {"obra": None})
        for metodo, rota, corpo, status in (("GET", "obra?projeto=nada", None, 404), ("GET", "obra?projeto=../..", None, 404), ("GET", "obra.zip?projeto=loja", None, 404), ("GET", "obra.zip?projeto=../x", None, 404),
                                            ("GET", "obra-arquivo?projeto=loja&caminho=../obra.json", None, 404), ("POST", "obra-planejar", {"projeto": "loja", "texto": "x", "quais": ["gemini"]}, 400),
                                            ("POST", "obra-construir", {"projeto": "loja"}, 400), ("POST", "obra-pasta", {"projeto": "loja"}, 404), ("POST", "obra-nada", {"projeto": "loja"}, 404)):
            self.assertEqual(self.pedir(metodo, "/api/caderno/" + rota, corpo)[0], status, rota)
        self.assertEqual(self.pedir("GET", "/api/caderno/obra.zip?projeto=loja", Host="site.mau")[0], 403)
        # Sem conta em nenhuma, o plano falha com o motivo na tela.
        self.pedir("POST", "/api/caderno/obra-planejar", {"projeto": "loja", "texto": "x", "quais": ["gemini", "deepseek"]})
        for _ in range(200):
            obra = json.loads(self.pedir("GET", "/api/caderno/obra?projeto=loja")[1])["obra"]
            if obra["estado"] == "falhou":
                break
            time.sleep(0.02)
        self.assertIn("Falta a chave", obra["erro"])
        self.assertNotIn("contexto", obra)
        pasta = self.dados / "obras" / "loja" / "v1" / "arquivos"
        (pasta / "a.txt").write_text("oi")
        with mock.patch.object(caderno_web, "abrir_fora") as abrir:
            self.assertEqual(self.pedir("POST", "/api/caderno/obra-pasta", {"projeto": "loja"})[0], 200)
        abrir.assert_called_once_with(str(pasta.resolve()))  # a pasta temporária tem dois nomes no Mac e no Windows


if __name__ == "__main__":
    unittest.main()
