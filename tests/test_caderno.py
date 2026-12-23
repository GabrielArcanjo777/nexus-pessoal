"""O caderno: escolha do contexto, troca de decisão, leitura de resposta, importação e rotas."""
from __future__ import annotations

import http.client
import json
import re
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from agent import caderno, desktop
from agent.caderno import Caderno, extrair, ler_conversas, sugerir_da_conversa

NOTAS = [
    ("decisao", "O pagamento é por Pix, com 50% de sinal na encomenda."),
    ("decisao", "O site é feito em Next.js e hospedado na Vercel."),
    ("tarefa", "Criar a página do cardápio com foto dos bolos."),
    ("problema", "O formulário de encomenda aceita data que já passou."),
    ("informacao", "A cor da marca é rosa queimado."),
]


def no(numero, pai, papel, texto):
    return {"id": numero, "parent": pai, "message": {"author": {"role": papel}, "create_time": 1_790_000_000, "content": {"parts": [texto]}}}


class Base(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # o Windows não apaga banco aberto
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.dados = desktop.prepare_home(self.pasta / "home")
        self.storage = desktop.open_storage(self.dados)
        self.addCleanup(self.storage.close)
        self.caderno = Caderno(self.storage)

    def loja(self):
        slug = self.caderno.criar_projeto("Loja da Ana", "Bolo por encomenda.")["slug"]
        return slug, [self.caderno.guardar(slug, tipo, texto) for tipo, texto in NOTAS]


class ContextoTest(Base):
    def test_projeto_novo_comeca_vazio(self):
        projeto = self.caderno.criar_projeto("Loja da Ana")
        self.assertEqual((projeto["nome"], projeto["notas"], projeto["abertas"]), ("Loja da Ana", 0, 0))

    @mock.patch.object(caderno, "PROJETO_PEQUENO", 0)
    def test_leva_o_assunto_primeiro_e_as_decisoes_sempre(self):
        slug, notas = self.loja()
        contexto = self.caderno.montar(slug, "como cobrar o cliente")
        self.assertEqual([(n["id"], n["motivo"]) for n in contexto["escolhidas"]],
                         [(notas[0]["id"], "decisão sobre o assunto"), (notas[1]["id"], "decisão do projeto")])
        self.assertIn("50% de sinal", contexto["texto"])
        self.assertNotIn("rosa", contexto["texto"])
        self.assertLess(contexto["tokens"], contexto["tokens_tudo"])

    @mock.patch.object(caderno, "PROJETO_PEQUENO", 0)
    def test_a_escolha_da_pessoa_vale_mais_que_a_busca(self):
        slug, notas = self.loja()
        contexto = self.caderno.montar(slug, "como cobrar o cliente", com=[notas[4]["id"]], sem=[notas[0]["id"], notas[1]["id"]])
        self.assertEqual([n["id"] for n in contexto["escolhidas"]], [notas[4]["id"]])

    @mock.patch.object(caderno, "PROJETO_PEQUENO", 0)
    def test_entende_verbo_conjugado(self):
        slug = self.caderno.criar_projeto("Loja")["slug"]
        sinal = self.caderno.guardar(slug, "informacao", "Sinal de 50%, no Pix.")["id"]
        foto = self.caderno.guardar(slug, "tarefa", "Pôr foto dos bolos no cardápio.")["id"]
        for pedido, certa in (("Como eu cobro a encomenda?", sinal), ("O cliente pagou, e agora?", sinal), ("Escreve a cobrança", sinal), ("Tirei as fotos", foto)):
            self.assertEqual([n["id"] for n in self.caderno.montar(slug, pedido)["escolhidas"]], [certa], pedido)

    def test_projeto_pequeno_leva_tudo_menos_tarefa_de_outro_assunto(self):
        """Achado na medição da memória: a busca não ligava "que horários" a "abre às 7h"."""
        slug = self.caderno.criar_projeto("Clínica")["slug"]
        for tipo, texto in (("informacao", "A clínica abre às 7h e para das 12h às 13h30."), ("decisao", "Não atendemos quarta-feira à tarde."), ("tarefa", "Renovar o alvará.")):
            self.caderno.guardar(slug, tipo, texto)
        texto = self.caderno.montar(slug, "Que horários de sessão eu ofereço numa quarta-feira?")["texto"]
        self.assertIn("abre às 7h", texto)
        self.assertNotIn("alvará", texto)

    def test_muitas_decisoes_tem_teto_e_as_do_assunto_vem_antes(self):
        slug = self.caderno.criar_projeto("Grande")["slug"]
        sinal = self.caderno.guardar(slug, "decisao", "Sinal de 50%, no Pix.")["id"]
        for i in range(60):
            self.caderno.guardar(slug, "decisao", f"Regra interna {i} sobre o {chr(97 + i % 26) * 5} {'z' * 80}.")
        contexto = self.caderno.montar(slug, "Como eu cobro?", limite=3000)
        self.assertEqual(contexto["escolhidas"][0]["id"], sinal)
        self.assertLess(contexto["tokens"], 1200)

    @mock.patch.object(caderno, "PROJETO_PEQUENO", 0)
    def test_sem_nada_do_assunto_leva_as_decisoes(self):
        slug, notas = self.loja()
        escolhidas = {n["id"] for n in self.caderno.montar(slug, "xyz")["escolhidas"]}
        self.assertEqual(escolhidas, {notas[0]["id"], notas[1]["id"]})

    def test_respeita_o_limite_e_nao_repete(self):
        slug = self.caderno.criar_projeto("Cheio")["slug"]
        for i in range(30):
            self.caderno.guardar(slug, "informacao", f"Frete número {i} para o bairro {chr(65 + i % 26) * 6} custa {i * 3 + 7} reais por viagem de moto.")
        repetida = "Frete grátis para compra grande acima de duzentos reais."
        self.caderno.guardar(slug, "informacao", repetida)
        self.caderno.guardar(slug, "informacao", repetida)
        contexto = self.caderno.montar(slug, "calcular o frete", limite=300)
        self.assertLessEqual(contexto["tokens"], 300)
        self.assertIn("não coube no limite", {n["motivo"] for n in contexto["fora"]})
        self.assertLessEqual(contexto["texto"].count(repetida), 1)

    def test_projetos_nao_se_misturam(self):
        slug, notas = self.loja()
        outro = self.caderno.criar_projeto("Outro")["slug"]
        self.assertEqual(self.caderno.montar(outro, "como cobrar o cliente")["escolhidas"], [])
        with self.assertRaises(KeyError):
            self.caderno.guardar(outro, "decisao", "Pix com 30%.", troca=notas[0]["id"])


class AnotacaoTest(Base):
    def test_decisao_nova_troca_a_antiga(self):
        slug, notas = self.loja()
        nova = "O pagamento é por Pix, com 30% de sinal."
        [achada] = self.caderno.parecidas(slug, "decisao", nova)
        self.assertEqual((achada["id"], achada["muda"]), (notas[0]["id"], True))
        self.caderno.guardar(slug, "decisao", nova, troca=achada["id"])
        textos = [n["texto"] for n in self.caderno.notas(slug)]
        self.assertIn(nova, textos)
        self.assertNotIn(NOTAS[0][1], textos)
        self.assertNotIn("50%", self.caderno.montar(slug, "pagamento por pix")["texto"])

    def test_em_vez_de_aponta_a_decisao_que_sai(self):
        slug, notas = self.loja()
        [achada] = self.caderno.parecidas(slug, "decisao", "Vai ficar na Netlify em vez da Vercel")
        self.assertEqual(achada["id"], notas[1]["id"])
        self.assertEqual(self.caderno.parecidas(slug, "decisao", "Vender brigadeiro também"), [])

    def test_fazer_reabrir_editar_e_apagar(self):
        slug, notas = self.loja()
        problema = notas[3]["id"]
        self.assertTrue(self.caderno.mudar(problema, feita=True)["feita"])
        self.assertIn("## Já feito", self.caderno.resumo(slug))
        self.assertFalse(self.caderno.mudar(problema, feita=False)["feita"])
        self.assertEqual(self.caderno.mudar(problema, texto="Outra coisa")["texto"], "Outra coisa")
        self.caderno.mudar(problema, apagar=True)
        self.assertNotIn(problema, [n["id"] for n in self.caderno.notas(slug)])
        with self.assertRaises(KeyError):
            self.caderno.mudar(problema, texto="de volta")

    def test_senha_e_mascarada_e_telefone_fica(self):
        slug = self.caderno.criar_projeto("Contatos")["slug"]
        nota = self.caderno.guardar(slug, "informacao", "Ana: 21 99999-0000, senha: bolo1234")
        self.assertIn("99999-0000", nota["texto"])
        self.assertNotIn("bolo1234", nota["texto"])
        self.assertNotIn("bolo1234", (self.dados / "events.jsonl").read_text(encoding="utf-8"))

    def test_recusa_vazio_tipo_errado_e_registro_interno(self):
        slug, _ = self.loja()
        for tipo, texto in (("decisao", "  "), ("poema", "oi"), ("decisao", "a" * 8001)):
            with self.assertRaises(ValueError):
                self.caderno.guardar(slug, tipo, texto)
        interno = next(e for e in self.storage.list("fact") if e.metadata.get("aop_section"))
        with self.assertRaises(KeyError):
            self.caderno.mudar(interno.id, apagar=True)


class RespostaTest(Base):
    RESPOSTA = """Claro! Aqui está o plano.

## Decisões
- Vamos usar a API oficial do WhatsApp.
- O pagamento é por Pix, com 30% de sinal.

**Próximos passos**
1. Criar a tabela `encomendas`.
2. Criar a página do cardápio com foto dos bolos.

```js
const erro = "não funciona nada aqui";
```

Hoje o formulário quebra se a data ficar vazia. Quer que eu escreva o código?"""

    def test_separa_por_tipo_e_pula_codigo_pergunta_e_enfeite(self):
        itens = [(i["tipo"], i["texto"]) for i in extrair(self.RESPOSTA)]
        self.assertEqual(itens, [
            ("decisao", "Vamos usar a API oficial do WhatsApp."),
            ("decisao", "O pagamento é por Pix, com 30% de sinal."),
            ("tarefa", "Criar a tabela encomendas."),
            ("tarefa", "Criar a página do cardápio com foto dos bolos."),
            ("problema", "Hoje o formulário quebra se a data ficar vazia."),
        ])

    def test_nao_repete_o_guardado_e_avisa_a_troca(self):
        slug, notas = self.loja()
        sugestoes = {s["texto"]: s for s in self.caderno.sugerir(slug, self.RESPOSTA)}
        self.assertNotIn(NOTAS[2][1], sugestoes)
        self.assertEqual(sugestoes["O pagamento é por Pix, com 30% de sinal."]["troca"]["id"], notas[0]["id"])
        self.assertIsNone(sugestoes["Criar a tabela encomendas."]["troca"])


class ImportarTest(Base):
    def zip(self, nome, dados):
        caminho = self.pasta / "x.zip"
        with zipfile.ZipFile(caminho, "w") as pacote:
            pacote.writestr(nome, json.dumps(dados))
        return caminho

    def test_chatgpt_segue_so_o_ramo_final(self):
        mapa = {"a": no("a", None, "user", "Como entrego?"), "b": no("b", "a", "assistant", "Vamos usar drone na entrega."),
                "c": no("c", "a", "user", "Vamos usar motoboy na entrega.")}
        [conversa] = ler_conversas(self.zip("pasta/conversations.json", [{"title": "Entrega", "create_time": 1_790_000_000, "current_node": "c", "mapping": mapa}]))
        self.assertEqual((conversa["de"], conversa["titulo"], conversa["data"]), ("ChatGPT", "Entrega", "2026-09-21"))
        slug = self.caderno.criar_projeto("Loja")["slug"]
        self.assertEqual([s["texto"] for s in sugerir_da_conversa(self.caderno, slug, conversa)], ["Vamos usar motoboy na entrega."])

    def test_claude_e_arquivo_errado(self):
        [conversa] = ler_conversas(self.zip("conversations.json", [{"name": "Natal", "updated_at": "2026-12-10T10:00:00Z",
                                                                   "chat_messages": [{"sender": "human", "text": "Ficou decidido que tem panetone."}]}]))
        self.assertEqual((conversa["de"], conversa["mensagens"][0][0]), ("Claude", "user"))
        ruim = self.pasta / "foto.zip"
        ruim.write_bytes(b"\x89PNG nada")
        for caminho in (ruim, self.zip("outra.json", []), self.zip("conversations.json", [])):
            with self.assertRaises(ValueError):
                ler_conversas(caminho)


class ZipBombaTest(Base):
    def test_zip_que_abre_enorme_e_recusado_antes_de_abrir(self):
        arquivo = self.pasta / "bomba.zip"
        with zipfile.ZipFile(arquivo, "w", zipfile.ZIP_DEFLATED) as pacote:
            pacote.writestr("conversations.json", b"[" + b" " * 5_000_000 + b"]")
        with self.assertRaisesRegex(ValueError, "fora do normal"):
            ler_conversas(arquivo)


class Servidor(Base):
    def setUp(self):
        super().setUp()
        with mock.patch.dict("os.environ"):
            __import__("os").environ.pop("NEXUS_DESKTOP_AUTH", None)
            self.servidor, self.url = desktop.build_server(self.storage, self.dados)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self.servidor.server_close)
        self.addCleanup(self.servidor.shutdown)
        self.casa = f"127.0.0.1:{self.servidor.server_port}"
        self.codigo = re.search(r'CODIGO = "([^"]+)"', self.pedir("GET", "/")[1])[1]

    def pedir(self, metodo, caminho, corpo=None, **trocar):
        conexao = http.client.HTTPConnection("127.0.0.1", self.servidor.server_port, timeout=10)
        cabecalhos = {"Host": self.casa}
        if metodo == "POST":
            cabecalhos |= {"Origin": f"http://{self.casa}", "X-Nexus-CSRF": self.codigo}
        cabecalhos |= {k.replace("_", "-"): v for k, v in trocar.items()}
        dados = corpo if isinstance(corpo, bytes) or corpo is None else json.dumps(corpo).encode()
        try:
            conexao.request(metodo, caminho, dados, cabecalhos)
            resposta = conexao.getresponse()
            return resposta.status, resposta.read().decode()
        finally:
            conexao.close()


class RotasTest(Servidor):
    def test_caminho_inteiro(self):
        self.assertEqual(self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})[0], 200)
        nota = json.loads(self.pedir("POST", "/api/caderno/guardar", {"projeto": "loja", "tipo": "decisao", "texto": "Sinal de 50% no Pix."})[1])["nota"]
        conferir = json.loads(self.pedir("POST", "/api/caderno/guardar", {"projeto": "loja", "tipo": "decisao", "texto": "Sinal de 30% no Pix.", "conferir": True})[1])
        self.assertEqual(conferir["parecidas"][0]["id"], nota["id"])
        contexto = json.loads(self.pedir("POST", "/api/caderno/montar", {"projeto": "loja", "pedido": "cobrar"})[1])
        self.assertIn("50%", contexto["texto"])
        self.assertEqual(json.loads(self.pedir("GET", "/api/caderno/projetos")[1])["projetos"][0]["notas"], 1)

    def test_outro_site_nao_le_nem_escreve(self):
        self.assertEqual(self.pedir("GET", "/", Host="site.mau")[0], 403)
        self.assertEqual(self.pedir("GET", "/api/caderno/projetos", Host="site.mau")[0], 403)
        for trocar in ({"Origin": "http://site.mau"}, {"X_Nexus_CSRF": "errado"}, {"X_Nexus_CSRF": ""}):
            self.assertEqual(self.pedir("POST", "/api/caderno/projetos", {"nome": "X"}, **trocar)[0], 403)

    def test_erros_viram_mensagem(self):
        for caminho, corpo, status in (("guardar", {"projeto": "nada", "tipo": "decisao", "texto": "x"}, 404), ("montar", {"projeto": "nada"}, 404),
                                       ("conversa", {"projeto": "nada", "numero": 5}, 404), ("sumiu", {}, 404), ("projetos", {"nome": ""}, 400),
                                       ("importar", b"nada", 400), ("projetos", b"{", 400)):
            codigo, texto = self.pedir("POST", "/api/caderno/" + caminho, corpo)
            self.assertEqual(codigo, status, caminho)
            self.assertTrue(json.loads(texto)["error"])

    def test_tela_carrega_a_rede(self):
        self.assertIn('src="/assets/rede.js"', self.pedir("GET", "/")[1])
        status, codigo = self.pedir("GET", "/assets/rede.js")
        self.assertEqual(status, 200)
        self.assertIn("window.Rede", codigo)
        self.assertEqual(self.pedir("GET", "/assets/rede.js", Host="site.mau")[0], 403)

    def test_ninguem_abre_o_nexus_em_moldura(self):
        for caminho in ("/", "/painel", "/api/caderno/projetos", "/nada"):
            conexao = http.client.HTTPConnection("127.0.0.1", self.servidor.server_port, timeout=10)
            conexao.request("GET", caminho, headers={"Host": self.casa})
            resposta = conexao.getresponse()
            self.assertEqual(resposta.getheader("X-Frame-Options"), "DENY", caminho)
            conexao.close()

    def test_gravacoes_ao_mesmo_tempo_nao_se_apagam(self):
        self.pedir("POST", "/api/caderno/projetos", {"nome": "Loja"})
        respostas = []
        pedidos = [threading.Thread(target=lambda i=i: respostas.append(
            self.pedir("POST", "/api/caderno/guardar", {"projeto": "loja", "tipo": "tarefa", "texto": f"tarefa {i}"})[0])) for i in range(40)]
        for pedido in pedidos:
            pedido.start()
        for pedido in pedidos:
            pedido.join()
        self.assertEqual(respostas, [200] * 40)
        notas = json.loads(self.pedir("GET", "/api/caderno/notas?projeto=loja")[1])["notas"]
        self.assertEqual({n["texto"] for n in notas}, {f"tarefa {i}" for i in range(40)})

    def test_json_fundo_demais_vira_erro_claro(self):
        self.assertEqual(self.pedir("POST", "/api/caderno/projetos", b'{"a":' + b"[" * 50_000)[0], 400)

    def test_painel_completo_continua(self):
        status, pagina = self.pedir("GET", "/painel")
        self.assertEqual(status, 200)
        self.assertIn("Integrações", pagina)
        self.assertIn('href="/"', pagina)
        self.assertEqual(self.pedir("GET", "/api/projects")[0], 200)

    def test_com_login_so_abre_o_painel_completo(self):
        with mock.patch.dict("os.environ", {"NEXUS_DESKTOP_AUTH": "1"}):
            servidor, _ = desktop.build_server(self.storage, self.dados)
        self.addCleanup(servidor.server_close)
        self.assertEqual(servidor.RequestHandlerClass.__name__, "DashboardHandler")


if __name__ == "__main__":
    unittest.main()
