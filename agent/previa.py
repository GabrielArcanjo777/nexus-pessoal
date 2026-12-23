"""Mostra o site construído funcionando, dentro do NEXUS.

O código foi escrito por uma IA, então roda separado: cada projeto ganha uma porta só dele. Para o
navegador, outra porta é outro site, e o que roda ali não lê a página do NEXUS, as chaves nem o banco.
Os erros que só aparecem com o site aberto voltam para a tela por mensagem.
"""
from __future__ import annotations

import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import PurePosixPath
from typing import Any

#: Escrito aqui porque no Windows o registro pode dizer que .js é texto, e aí o navegador não roda.
TIPOS = {".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
         ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon",
         ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".mp3": "audio/mpeg", ".mp4": "video/mp4", ".txt": "text/plain", ".md": "text/plain", ".xml": "text/xml"}
_TEXTO = ("text/", "application/json", "image/svg")
REGRAS = ("default-src 'self' https: data: blob: 'unsafe-inline' 'unsafe-eval'; object-src 'none'; form-action 'self' https:; "
          "frame-ancestors http://127.0.0.1:* http://localhost:*")
#: Uma linha só, para o número da linha nos erros continuar certo.
OLHO = ("<script>(function(){function m(t){if(parent!==window)parent.postMessage({nexus:'erro',texto:String(t).slice(0,300)},'*')}"
        "function f(u){return String(u||'').replace(location.origin+'/','')}"
        "addEventListener('error',function(e){var a=e.target;if(a&&a!==window&&(a.src||a.href))m('Não carregou '+f(a.src||a.href));"
        "else m(e.message+(e.filename?' ('+f(e.filename)+', linha '+e.lineno+')':''))},true);"
        "addEventListener('unhandledrejection',function(e){m(e.reason&&e.reason.message||e.reason)})})()</script>").encode()
_PRECISA_MONTAR = re.compile(r"<script[^>]+src=[\"'][^\"']+\.(tsx?|jsx|vue)[\"']", re.I)


def pagina_de(arquivos: dict[str, str]) -> str | None:
    """A página que abre o projeto, ou None quando ele não roda direto no navegador."""
    paginas = sorted((n for n in arquivos if n.lower().endswith((".html", ".htm"))),
                     key=lambda n: (PurePosixPath(n).stem.lower() != "index", n.count("/"), n))
    return next((n for n in paginas if not _PRECISA_MONTAR.search(arquivos[n])), None)


def com_olho(pagina: bytes) -> bytes:
    """Põe o vigia antes de qualquer script da página, sem tirar o `<!doctype>` do começo."""
    for marca in (rb"<head\b[^>]*>", rb"<html\b[^>]*>", rb"<!doctype[^>]*>"):
        if achou := re.search(marca, pagina, re.I):
            return pagina[:achou.end()] + OLHO + pagina[achou.end():]
    return OLHO + pagina


class Previas:
    def __init__(self, obras: Any):
        self.obras, self.trava = obras, threading.Lock()
        self.abertas: dict[str, ThreadingHTTPServer] = {}

    def abrir(self, slug: str) -> str:
        pagina = (self.obras.ver(slug) or {}).get("pagina")
        if not pagina:
            raise KeyError("Este projeto não abre direto no navegador.")
        with self.trava:
            if slug not in self.abertas:
                servidor = ThreadingHTTPServer(("127.0.0.1", 0), self._porteiro(slug))
                servidor.daemon_threads = True
                threading.Thread(target=servidor.serve_forever, daemon=True).start()
                self.abertas[slug] = servidor
            return f"http://127.0.0.1:{self.abertas[slug].server_port}/{urllib.parse.quote(pagina)}"

    def fechar(self, slug: str) -> None:
        with self.trava:
            servidor = self.abertas.pop(slug, None)
        if servidor:
            servidor.shutdown()
            servidor.server_close()

    def _porteiro(self, slug: str) -> type[BaseHTTPRequestHandler]:
        obras = self.obras

        class Porteiro(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                    return self._mandar(403, b"", "text/plain")
                nome = urllib.parse.unquote(urllib.parse.urlparse(self.path).path).lstrip("/")
                conteudo = obras.bytes_de(slug, nome + "index.html" if not nome or nome.endswith("/") else nome)
                if conteudo is None:
                    return self._mandar(204 if nome == "favicon.ico" else 404, b"", "text/plain")
                tipo = TIPOS.get(PurePosixPath(nome or "index.html").suffix.lower(), "text/html" if nome.endswith("/") else "application/octet-stream")
                return self._mandar(200, com_olho(conteudo) if tipo == "text/html" else conteudo, tipo)

            def _mandar(self, status: int, corpo: bytes, tipo: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", tipo + ("; charset=utf-8" if tipo.startswith(_TEXTO) else ""))
                self.send_header("Content-Length", str(len(corpo)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", REGRAS)
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, *_: Any) -> None:
                pass

        return Porteiro


__all__ = ["Previas", "pagina_de", "com_olho"]
