"""Documentos do projeto: leitura de cada tipo, limite por pergunta, quem recebe e as rotas."""
from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
import zipfile
from unittest import mock

from test_conversa import ComProgramas

from agent import desktop, documentos
from agent.conexoes import CRIATIVA, EXATA
from agent.documentos import ler

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
X = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def pdf(texto: str) -> bytes:
    desenho = f"BT /F1 12 Tf 40 700 Td ({texto}) Tj ET".encode("latin-1")
    objetos = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(desenho), desenho), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"]
    saida, lugares = b"%PDF-1.4\n", []
    for i, objeto in enumerate(objetos, 1):
        lugares.append(len(saida))
        saida += b"%d 0 obj%s\nendobj\n" % (i, objeto)
    tabela = b"".join(b"%010d 00000 n \n" % lugar for lugar in lugares)
    return saida + b"xref\n0 6\n0000000000 65535 f \n" + tabela + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(saida)


class DocumentosTest(ComProgramas):
    def arquivo(self, nome, conteudo):
        caminho = self.pasta / nome
        if isinstance(conteudo, dict):
            with zipfile.ZipFile(caminho, "w") as pacote:
                for dentro, texto in conteudo.items():
                    pacote.writestr(dentro, texto)
        else:
            caminho.write_bytes(conteudo)
        return caminho

    def ler(self, nome, conteudo):
        return ler(nome, self.arquivo(nome, conteudo))

    def test_le_cada_tipo(self):
        self.assertIn("2 anos de suporte na Seadrill", self.ler("cv.pdf", pdf("Currículo: 2 anos de suporte na Seadrill")))
        self.assertEqual(self.ler("cv.docx", {"word/document.xml": f"<w:document {W}><w:body><w:p><w:r><w:t>Gabriel</w:t></w:r><w:r><w:t> Crispim</w:t></w:r></w:p>"
                                                                   "<w:p><w:r><w:t>Python</w:t><w:tab/><w:t>básico</w:t></w:r></w:p></w:body></w:document>"}), "Gabriel Crispim\nPython\tbásico")
        self.assertEqual(self.ler("aula.pptx", {f"ppt/slides/slide{n}.xml": f"<p:sld {A}><a:p><a:r><a:t>Tela {n}</a:t></a:r></a:p></p:sld>" for n in (10, 2)}), "## Slide 1\nTela 2\n\n## Slide 2\nTela 10")
        self.assertEqual(self.ler("vagas.xlsx", {
            "xl/workbook.xml": f'<workbook {X}><sheets><sheet name="Vagas"/></sheets></workbook>',
            "xl/sharedStrings.xml": f"<sst {X}><si><t>Empresa</t></si><si><r><t>Von</t></r><r><t>ex</t></r></si></sst>",
            "xl/worksheets/sheet1.xml": f'<worksheet {X}><sheetData><row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Salário</t></is></c></row><row><c t="s"><v>1</v></c><c><v>1300</v></c></row></sheetData></worksheet>',
        }), "## Vagas\nEmpresa | Salário\nVonex | 1300")
        self.assertEqual(self.ler("nota.txt", "Olá, São João".encode("cp1252")), "Olá, São João")
        self.assertEqual(self.ler("nota.csv", "a;b\r\n1;2".encode("utf-8-sig")), "a;b\n1;2")

    def test_o_que_nao_da_para_ler_diz_o_motivo(self):
        for nome, conteudo, motivo in (("foto.png", b"x", "Imagem ainda não dá"), ("velho.doc", b"x", "salve como .docx"), ("vazio.pdf", pdf(""), "é uma foto"), ("ruim.pdf", b"nada", "Não consegui ler"),
                                       ("ruim.docx", b"nada", "defeito"), ("sem.docx", {"outro.xml": "x"}, "defeito"), ("app.exe", b"MZ\0\0", "Não sei ler"), ("branco.txt", b"  \n", "Não achei texto"),
                                       ("bomba.docx", {"word/document.xml": '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'}, "Não consegui abrir")):
            with self.assertRaisesRegex(ValueError, motivo, msg=nome):
                self.ler(nome, conteudo)
        with mock.patch.object(documentos, "MAX_ABERTO", 10), self.assertRaisesRegex(ValueError, "grande demais"):
            self.ler("cheio.docx", {"word/document.xml": "x" * 100})

    def test_todas_as_ias_recebem_e_desligar_tira(self):
        slug, _ = self.loja()
        guardado = self.caderno.documentos.guardar(slug, "Currículo.txt", self.arquivo("cv.txt", "Técnico pelo IFRJ. senha: hunter2-super-secreta".encode()))
        visto = self.falar(slug, "claude", "Procure vagas")
        self.falar(slug, "chatgpt", "E agora?", conversa_id=visto["id"])
        for nome in ("claude", "codex"):
            texto = self.recebeu(nome)["texto"]
            self.assertIn('nome="Currículo.txt">\nTécnico pelo IFRJ.', texto)
            self.assertNotIn("hunter2", texto)
            self.assertLess(texto.index("Técnico pelo IFRJ"), texto.index("## O que eu quero agora"))
        self.assertIn("Currículo.txt", visto["mensagens"][0]["skills"])
        self.assertIn("Técnico pelo IFRJ", self.caderno.montar(slug, "vagas")["texto"])
        self.caderno.documentos.ligar(slug, guardado["id"], False)
        self.falar(slug, "claude", "De novo", conversa_id=visto["id"])
        self.assertNotIn("Técnico pelo IFRJ", self.recebeu("claude")["texto"])
        self.assertEqual(self.caderno.documentos.lista(self.caderno.criar_projeto("Outro")["slug"]), [])

    def test_documento_grande_e_cortado_e_avisa(self):
        slug, _ = self.loja()
        papeis = self.caderno.documentos
        papeis.guardar(slug, "curto.txt", self.arquivo("a.txt", b"curto inteiro"))
        papeis.guardar(slug, "longo.txt", self.arquivo("b.txt", b"x" * 500))
        with mock.patch.object(documentos, "MAX_POR_PERGUNTA", 100):
            self.assertEqual([(d["nome"], d["letras"], d["vao"]) for d in papeis.lista(slug)], [("curto.txt", 13, 13), ("longo.txt", 500, 87)])
            self.assertIn("curto inteiro", papeis.texto(slug))
            self.assertIn("cortado: aqui foram 87 de 500", papeis.texto(slug))

    def test_mandar_de_novo_atualiza_e_apagar_projeto_leva_para_a_lixeira(self):
        slug, _ = self.loja()
        papeis = self.caderno.documentos
        for texto in (b"um", b"dois"):
            papeis.guardar(slug, "../cv.txt", self.arquivo("a.txt", texto))
        self.assertEqual([d["nome"] for d in papeis.lista(slug)], [".. cv.txt"])
        self.assertIn("dois", papeis.texto(slug))
        with mock.patch.object(documentos, "MAX_DOCUMENTOS", 1), self.assertRaisesRegex(ValueError, "Tire um"):
            papeis.guardar(slug, "outro.txt", self.arquivo("a.txt", b"x"))
        self.caderno.apagar_projeto(slug, self.pasta / "lixeira")
        self.assertTrue(list((self.pasta / "lixeira" / "documentos").glob("*.json")))
        self.assertEqual(papeis.lista(slug), [])

    def test_rotas(self):
        slug, _ = self.loja()
        servidor, endereco = desktop.build_server(self.storage, self.dados)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        porta = servidor.server_port

        def pedir(metodo, caminho, corpo=None, **cabecalhos):
            conexao = http.client.HTTPConnection("127.0.0.1", porta, timeout=20)
            conexao.request(metodo, caminho, corpo, cabecalhos)
            resposta = conexao.getresponse()
            texto = resposta.read().decode()
            conexao.close()
            return resposta.status, texto

        codigo = pedir("GET", "/")[1].split('CODIGO = "')[1].split('"')[0]
        dono = {"X-Nexus-CSRF": codigo, "Origin": endereco.rstrip("/")}
        destino = f"/api/caderno/documento?projeto={slug}&nome=" + urllib.parse.quote("Currículo.txt")
        self.assertEqual(pedir("POST", destino, b"oi")[0], 403)
        status, corpo = pedir("POST", destino, "Olá".encode(), **dono)
        self.assertEqual((status, json.loads(corpo)["documentos"][0]["nome"]), (200, "Currículo.txt"))
        ident = json.loads(corpo)["documentos"][0]["id"]
        self.assertEqual(pedir("POST", f"/api/caderno/documento?projeto={slug}&nome=a.png", b"x", **dono)[0], 400)
        self.assertEqual(pedir("POST", "/api/caderno/documento?projeto=nada&nome=a.txt", b"x", **dono)[0], 404)
        mandar = lambda rota, **d: pedir("POST", "/api/caderno/" + rota, json.dumps({"projeto": slug, **d}), **dono)  # noqa: E731
        self.assertFalse(json.loads(mandar("documento-ligar", id=ident, ligado=False)[1])["documentos"][0]["ligado"])
        self.assertEqual(mandar("documento-apagar", id="../../x")[0], 404)
        self.assertEqual(json.loads(mandar("documento-apagar", id=ident)[1])["documentos"], [])
        novo = json.loads(mandar("mudar-projeto", nome="Bolos da Ana", sobre="Bolo por encomenda no Rio.")[1])
        self.assertEqual((novo["slug"], novo["nome"], novo["sobre"], novo["notas"]), (slug, "Bolos da Ana", "Bolo por encomenda no Rio.", 5))
        self.assertEqual(mandar("mudar-projeto", nome=" ")[0], 400)
        self.assertEqual([mandar("temperatura", ia="claude", valor=v)[0] for v in (0.2, None, 2, "quente", True)], [200, 200, 400, 400, 400])


class TemperaturaTest(ComProgramas):
    def test_claude_e_chatgpt_recebem_por_escrito(self):
        slug, _ = self.loja()
        for valor, tem, nao_tem in ((0.1, EXATA, CRIATIVA), (0.9, CRIATIVA, EXATA)):
            for ia, nome in (("claude", "claude"), ("chatgpt", "codex")):
                self.conversas.ias.esquentar(ia, valor)
                self.falar(slug, ia, "Oi")
                recebeu = self.recebeu(nome)
                tudo = recebeu["texto"] + " ".join(recebeu["args"])
                self.assertIn(tem, tudo)
                self.assertNotIn(nao_tem, tudo)
        self.conversas.ias.esquentar("claude", None)
        self.falar(slug, "claude", "Oi")
        self.assertNotIn(CRIATIVA, " ".join(self.recebeu("claude")["args"]))
