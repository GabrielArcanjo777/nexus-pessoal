"""Tela simples do NEXUS, servida junto com o painel completo.

`/` é o caderno. `/painel` é o painel antigo: segue no endereço, para quem usa login, mas não
aparece no menu. As rotas do caderno
ficam em `/api/caderno/*` e seguem as mesmas guardas do painel: só esta máquina,
Host e Origin conhecidos e o código da página em toda escrita.
"""
from __future__ import annotations

import html
import json
import re
import secrets
import tempfile
import threading
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import dashboard
from .caderno import Caderno, ler_conversas, sugerir_da_conversa
from .conexoes import Falha, Resposta, abrir_fora
from .conversa import Conversas
from .documentos import MAX_ARQUIVO as MAX_DOCUMENTO
from .ias import Ias, OpenRouter
from .obra import Obras
from .previa import Previas
from .skills import ver as ver_skill

PAGINA = Path(__file__).resolve().parent / "static" / "caderno.html"
REDE = PAGINA.with_name("rede.js")
PREFIXO = "/api/caderno/"
VOLTA = """<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>NEXUS</title>
<style>@font-face{{font-family:Arco;src:url(/assets/fonts/ga-arco-bold.woff2)}}body{{margin:0;min-height:100vh;display:grid;place-content:center;padding:24px;color:#fff;background:#2b1140;font:1.125rem/1.5 "Segoe UI",sans-serif}}h1{{margin:0 0 8px;font:2.5rem/1.1 Arco,sans-serif}}p{{margin:0;max-width:46ch}}</style>
<h1>{titulo}</h1><p>{texto}</p></html>"""
MAX_JSON = 1_048_576
MAX_ARQUIVO = 600 * 1024 * 1024  # a exportação do ChatGPT passa fácil de 100 MB


class _Recusa(Exception):
    def __init__(self, mensagem: str, status: int = 400):
        super().__init__(mensagem)
        self.status = status


def _lista(valor) -> list[str]:
    if valor is None:
        return []
    if not isinstance(valor, list) or not all(isinstance(v, str) for v in valor):
        raise ValueError("Lista inválida.")
    return valor


def handler(storage, vault=None, **opcoes):
    codigo = opcoes.pop("csrf_token", None) or secrets.token_urlsafe(32)
    completo = dashboard.handler(storage, vault, csrf_token=codigo, **opcoes)
    importadas: dict[str, list] = {}  # só na memória: a conversa inteira não vai para o banco
    andando: dict[str, Resposta] = {}
    trava = threading.Lock()
    ias = Ias(storage.data_dir)
    obras = Obras(storage.data_dir / "obras", ias)
    previas = Previas(obras)

    def conversas(caderno: Caderno) -> Conversas:
        return Conversas(caderno, andando, trava, ias)

    def ler(caderno: Caderno, rota: str, q: dict[str, str]):
        if rota == "projetos":
            return {"projetos": caderno.projetos()}
        if rota == "notas":
            return {"notas": caderno.notas(q.get("projeto", ""))}
        if rota == "resumo":
            return {"texto": caderno.resumo(q.get("projeto", ""))}
        if rota == "skills":
            return caderno.skills.lista(caderno._projeto(q.get("projeto", ""))["slug"])
        if rota == "documentos":
            return {"documentos": caderno.documentos.lista(caderno._projeto(q.get("projeto", ""))["slug"])}
        if rota == "skill":
            return ver_skill(q.get("id", ""))
        if rota == "ias":
            return {"ias": ias.situacao()}
        if rota == "conversas":
            return {"conversas": conversas(caderno).lista(q.get("projeto", ""))}
        if rota == "ver":
            return conversas(caderno).ver(q.get("projeto", ""), q.get("id", ""))
        if rota in {"obra", "obra-arquivo"}:
            slug = caderno._projeto(q.get("projeto", ""))["slug"]
            return {"obra": obras.ver(slug)} if rota == "obra" else obras.arquivo(slug, q.get("caminho", ""))
        raise _Recusa("Rota não encontrada.", 404)

    def escrever(caderno: Caderno, rota: str, d: dict, casa: str = ""):
        slug = str(d.get("projeto") or "")
        if rota == "projetos":
            return caderno.criar_projeto(str(d.get("nome") or ""), str(d.get("sobre") or ""))
        if rota == "mudar-projeto":
            return caderno.mudar_projeto(slug, str(d.get("nome") or ""), str(d.get("sobre") or ""))
        if rota == "apagar-projeto":
            caderno._projeto(slug)
            lixeira = storage.data_dir / "lixeira" / f"{slug}-{datetime.now():%Y%m%d-%H%M%S-%f}"
            conversa = conversas(caderno)
            for item in conversa.lista(slug):
                conversa.apagar(slug, item["id"])
            previas.fechar(slug)
            obras.tirar(slug, lixeira / "construcoes")
            caderno.apagar_projeto(slug, lixeira)
            return {"ok": True}
        if rota == "skills":
            return {"ligadas": caderno.skills.ligar(caderno._projeto(slug)["slug"], _lista(d.get("ids")))}
        if rota in {"documento-ligar", "documento-apagar"}:
            slug, ident = caderno._projeto(slug)["slug"], str(d.get("id") or "")
            caderno.documentos.ligar(slug, ident, d.get("ligado") is True) if rota == "documento-ligar" else caderno.documentos.apagar(slug, ident)
            return {"documentos": caderno.documentos.lista(slug)}
        if rota == "temperatura":
            ias.esquentar(str(d.get("ia")), d.get("valor"))
            return {"ok": True}
        if rota == "guardar":
            if d.get("conferir"):
                parecidas = caderno.parecidas(slug, str(d.get("tipo")), str(d.get("texto") or ""))
                if parecidas:
                    return {"parecidas": parecidas}
            return {"nota": caderno.guardar(slug, str(d.get("tipo")), d.get("texto"),
                                            veio_de=str(d.get("veio_de") or ""), troca=d.get("troca"))}
        if rota == "mudar":
            return {"nota": caderno.mudar(str(d.get("id")), texto=d.get("texto"), feita=d.get("feita"), apagar=bool(d.get("apagar")))}
        if rota == "montar":
            limite = min(max(int(d.get("limite") or 1500), 200), 20_000)
            return caderno.montar(slug, d.get("pedido"), limite=limite, com=_lista(d.get("com")), sem=_lista(d.get("sem")))
        if rota == "sugerir":
            return {"sugestoes": caderno.sugerir(slug, d.get("texto"))}
        if rota == "conversa":
            trazidas = importadas.get("atual") or []
            numero = d.get("numero")
            if not isinstance(numero, int) or not 0 <= numero < len(trazidas):
                raise _Recusa("Escolha o arquivo de novo.", 404)
            return {"sugestoes": sugerir_da_conversa(caderno, slug, trazidas[numero]), "titulo": trazidas[numero]["titulo"]}
        if rota == "entrar":
            conexao = ias.pegar(str(d.get("ia")))
            if isinstance(conexao, OpenRouter):
                endereco = conexao.pedir_login(casa)
                try:
                    abrir_fora(endereco)
                except OSError:
                    pass  # a tela mostra o endereço para clicar
                return {"ok": True, "endereco": endereco}
            conexao.entrar()
            return {"ok": True}
        if rota == "ligar-ia":
            ias.ligar(str(d.get("ia")), d.get("ligada") is True)
            return {"ok": True}
        if rota == "chave":
            ias.com_chave(str(d.get("ia"))).conectar(str(d.get("chave") or ""))
            return {"ok": True}
        if rota == "esquecer-chave":
            ias.com_chave(str(d.get("ia"))).esquecer()
            return {"ok": True}
        if rota == "modelo":
            conexao = ias.pegar(str(d.get("ia")))
            if not hasattr(conexao, "escolher"):
                raise _Recusa("Essa IA usa o modelo do seu plano.")
            conexao.escolher(str(d.get("modelo") or ""))
            return {"ok": True}
        if rota == "perguntar":
            return conversas(caderno).enviar(slug, str(d.get("ia") or ""), str(d.get("texto") or ""), conversa_id=d.get("id"),
                                             conferir=bool(d.get("conferir")), repetir=bool(d.get("repetir")),
                                             com=_lista(d.get("com")), sem=_lista(d.get("sem")),
                                             quais=_lista(d.get("quais")), junta=str(d.get("junta") or ""),
                                             internet=d.get("internet") is True, anotar=d.get("anotar") is True)
        if rota == "parar":
            return conversas(caderno).parar(slug, str(d.get("id") or ""))
        if rota.startswith("obra-"):
            slug = caderno._projeto(slug)["slug"]
            if rota == "obra-planejar":
                return {"obra": obras.planejar(conversas(caderno), slug, str(d.get("texto") or ""), _lista(d.get("quais")), str(d.get("junta") or ""), d.get("do_zero") is True)}
            if rota == "obra-construir":
                return {"obra": obras.construir(slug, _lista(d.get("quais")), str(d.get("junta") or ""))}
            if rota == "obra-parar":
                return obras.parar(slug)
            if rota == "obra-previa":
                return {"endereco": previas.abrir(slug)}
            if rota == "obra-pasta":
                abrir_fora(str(obras.pasta(slug)))
                return {"ok": True}
        if rota == "apressar":
            return conversas(caderno).apressar(slug, str(d.get("id") or ""))
        if rota == "apagar-conversa":
            return conversas(caderno).apagar(slug, str(d.get("id") or ""))
        raise _Recusa("Rota não encontrada.", 404)

    class CadernoHandler(completo):
        def _local(self, escrita: bool = False) -> bool:
            porta = self.server.server_port
            casas = {f"127.0.0.1:{porta}", f"localhost:{porta}"}
            certo = self.client_address[0] in {"127.0.0.1", "::1"} and self.headers.get("Host") in casas
            if escrita:
                certo = (certo and self.headers.get("Origin") in {f"http://{c}" for c in casas}
                         and secrets.compare_digest(self.headers.get("X-Nexus-CSRF") or "", codigo))
            if not certo:
                self._json({"error": "Requisição local não autorizada."}, 403)
            return certo

        def _responder(self, acao) -> None:
            conexao = storage.reopen()
            try:
                self._json(acao(Caderno(conexao)))
            except _Recusa as erro:
                self._json({"error": str(erro)}, erro.status)
            except Falha as erro:
                self._json({"error": str(erro)}, 409)
            except OSError as erro:
                self.log_error("caderno: %r", erro)
                self._json({"error": "Não consegui abrir. Tente de novo."}, 500)
            except KeyError as erro:
                self._json({"error": str(erro.args[0]) if erro.args else "Não encontrado."}, 404)
            except (ValueError, TypeError) as erro:
                self._json({"error": str(erro)}, 400)
            except Exception as erro:  # noqa: BLE001 - a tela precisa de resposta; o detalhe vai para o log
                self.log_error("caderno: %r", erro)
                self._json({"error": "Algo falhou aqui dentro. Tente de novo."}, 500)
            finally:
                conexao.close()

        def _page(self, page, principal):
            volta = '<nav class="nav" id="nav">'
            return super()._page(page.replace(volta, volta + '<a class="nav-link" href="/"><span class="ico">←</span>Voltar</a>', 1), principal)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/painel":
                self.path = "/"
                return super().do_GET()
            if url.path == "/":
                if self._local():
                    self._send(PAGINA.read_text(encoding="utf-8").replace("__CODIGO__", codigo).encode(), "text/html; charset=utf-8",
                               regras="; frame-src http://127.0.0.1:*")  # a prévia do site construído
                return None
            if url.path == "/assets/rede.js":
                if self._local():
                    self._send(REDE.read_bytes(), "text/javascript; charset=utf-8")
                return None
            if url.path.startswith("/volta/"):  # o navegador voltando do login do OpenRouter
                if self._local():
                    self._voltou(url.path[len("/volta/"):], urllib.parse.parse_qs(url.query).get("code", [""])[0])
                return None
            if url.path == PREFIXO + "obra.zip":
                if self._local():
                    self._zip(urllib.parse.parse_qs(url.query).get("projeto", [""])[0])
                return None
            if url.path.startswith(PREFIXO):
                if self._local():
                    q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
                    self._responder(lambda c: ler(c, url.path[len(PREFIXO):], q))
                return None
            return super().do_GET()

        def do_POST(self):
            caminho = urllib.parse.urlparse(self.path).path
            if not caminho.startswith(PREFIXO):
                return super().do_POST()
            if not self._local(escrita=True):
                return None
            rota = caminho[len(PREFIXO):]
            tamanho = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"\d{1,12}", tamanho) or int(tamanho) == 0:
                self._json({"error": "Corpo obrigatório."}, 400)
                return None
            if rota == "importar":
                return self._importar(int(tamanho))
            if rota == "documento":
                return self._documento(int(tamanho), {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()})
            if int(tamanho) > MAX_JSON:
                self._json({"error": "Texto grande demais."}, 413)
                return None
            try:
                dados = json.loads(self.rfile.read(int(tamanho)))
                if not isinstance(dados, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                self._json({"error": "JSON inválido."}, 400)
                return None
            self._responder(lambda c: escrever(c, rota, dados, f"http://localhost:{self.server.server_port}"))
            return None

        def _zip(self, slug: str) -> None:
            try:
                self._send(obras.zip(slug), "application/zip")
            except KeyError as erro:
                self._json({"error": str(erro.args[0])}, 404)

        def _voltou(self, volta: str, codigo_do_login: str) -> None:
            try:
                ias.pegar("openrouter").receber_login(volta, codigo_do_login)
                titulo, texto, status = "Conectado.", "Pode fechar esta aba e voltar ao NEXUS.", 200
            except (Falha, ValueError) as erro:
                titulo, texto, status = "Não conectou.", str(erro), 400
            self._send(VOLTA.format(titulo=html.escape(titulo), texto=html.escape(texto)).encode(), "text/html; charset=utf-8", status)

        def _receber(self, tamanho: int, arquivo: Path) -> None:
            with arquivo.open("wb") as saida:
                while tamanho > 0:
                    pedaco = self.rfile.read(min(tamanho, 1 << 20))
                    if not pedaco:
                        break
                    saida.write(pedaco)
                    tamanho -= len(pedaco)

        def _documento(self, tamanho: int, q: dict[str, str]) -> None:
            if tamanho > MAX_DOCUMENTO:
                self.close_connection = True
                self._json({"error": f"O documento passa de {MAX_DOCUMENTO >> 20} MB."}, 413)
                return
            with tempfile.TemporaryDirectory() as pasta:
                arquivo = Path(pasta) / "documento"
                self._receber(tamanho, arquivo)

                def guardar(caderno: Caderno):
                    slug = caderno._projeto(q.get("projeto", ""))["slug"]
                    caderno.documentos.guardar(slug, q.get("nome", ""), arquivo)
                    return {"documentos": caderno.documentos.lista(slug)}
                self._responder(guardar)

        def _importar(self, tamanho: int) -> None:
            if tamanho > MAX_ARQUIVO:
                self.close_connection = True
                self._json({"error": "Arquivo grande demais."}, 413)
                return
            with tempfile.TemporaryDirectory() as pasta:
                arquivo = Path(pasta) / "conversas"
                self._receber(tamanho, arquivo)

                def abrir(_caderno):
                    conversas = importadas["atual"] = ler_conversas(arquivo)
                    return {"conversas": [{"numero": i, "titulo": c["titulo"], "de": c["de"], "data": c["data"],
                                           "mensagens": len(c["mensagens"])} for i, c in enumerate(conversas)]}
                self._responder(abrir)

    return CadernoHandler


__all__ = ["handler"]
