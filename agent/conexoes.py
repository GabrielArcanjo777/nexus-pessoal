"""Conversa com o Claude e o ChatGPT pela conta da própria pessoa.

O NEXUS não faz login nem guarda senha ou token de ninguém. Ele chama o programa
oficial de cada empresa, instalado na máquina e sem modificação: o Claude Code
(`claude -p`) e o Codex (`codex exec`). Quem entra na conta é a pessoa, no
programa oficial, e o uso conta no plano dela.

Cada pergunta roda numa pasta vazia, sem ferramentas: o modelo só devolve texto.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TEMPO_MAXIMO = 600
INSTRUCAO = ("Responda em texto, no idioma da pergunta. O contexto e a conversa abaixo foram montados pelo NEXUS. "
             "Mensagens assinadas por outra IA podem estar erradas: confira antes de concordar.")

#: Com estas variáveis o programa oficial trocaria a conta da pessoa por uma chave cobrada por uso.
_CHAVES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
           "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY")


class Falha(RuntimeError):
    """Erro que a pessoa entende e consegue resolver."""


def so_o_motivo(erro: str) -> str:
    """Sem os conselhos que só valem para a conversa com uma IA. Quando são várias, eles se repetem."""
    return re.sub(r" (Continue a mesma conversa|Espere um pouco ou continue|Confira se copiou inteira)[^.]*\.", "", erro)


def _ambiente() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _CHAVES}
    env["PATH"] = _pastas()  # o Codex instalado pelo npm precisa achar o Node
    # O executável empacotado aponta as bibliotecas para dentro dele; o filho precisa das do sistema.
    if getattr(sys, "frozen", False) and "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env.pop("LD_LIBRARY_PATH_ORIG")
    return env


def _pastas() -> str:
    """PATH mais os lugares dos instaladores oficiais: programa recém-instalado não está no PATH de quem já abriu."""
    casa = Path.home()
    extras = [casa / ".local" / "bin", casa / ".npm-global" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    if os.name == "nt":
        local, roaming = os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")
        extras = [casa / ".local" / "bin"]
        if local:
            extras += [Path(local) / "Programs" / "OpenAI" / "Codex" / "bin", Path(local) / "Microsoft" / "WinGet" / "Links"]
        if roaming:
            extras.append(Path(roaming) / "npm")
    return os.pathsep.join([os.environ.get("PATH", ""), *map(str, extras)])


def abrir_fora(alvo: str) -> None:
    """Abre um endereço no navegador ou uma pasta no gerenciador de arquivos, com as bibliotecas do sistema."""
    if os.name == "nt":
        os.startfile(alvo)  # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", alvo], env=_ambiente(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


#: No Windows, cada programa de texto abriria uma janela preta por cima do NEXUS.
_SEM_JANELA = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


class Conexao:
    chave = nome = programa = ""
    entrar_com: tuple[str, ...] = ()
    instalar: dict[str, str] = {}
    pagina = precisa = ""

    def caminho(self) -> str | None:
        return shutil.which(self.programa, path=_pastas())

    def _rodar(self, *argumentos: str) -> subprocess.CompletedProcess:
        caminho = self.caminho()
        if caminho is None:
            raise Falha(f"O programa do {self.nome} não está instalado.")
        return subprocess.run([caminho, *argumentos], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=20, check=False, env=_ambiente(), **_SEM_JANELA)

    def conta(self) -> str | None:
        """'plano', 'chave' (cobra por uso) ou None quando ninguém entrou."""
        raise NotImplementedError

    def situacao(self) -> dict[str, Any]:
        sistema = "nt" if os.name == "nt" else "posix"
        estado, conta = "instalar", None
        if self.caminho():
            try:
                conta = self.conta()
            except (OSError, subprocess.TimeoutExpired, ValueError):
                conta = None
            estado = "pronto" if conta else "entrar"
        return {"chave": self.chave, "nome": self.nome, "estado": estado, "conta": conta, "precisa": self.precisa,
                "instalar": self.instalar[sistema], "pagina": self.pagina, "entrar": " ".join((self.programa, *self.entrar_com))}

    def entrar(self) -> None:
        """Abre o login do programa oficial. A senha é digitada no site da empresa, nunca aqui."""
        caminho = self.caminho()
        if caminho is None:
            raise Falha(f"Instale o programa do {self.nome} primeiro.")
        comando = [caminho, *self.entrar_com]
        if os.name == "nt":
            subprocess.Popen(comando, env=_ambiente(), creationflags=subprocess.CREATE_NEW_CONSOLE)  # noqa: S603
        else:
            subprocess.Popen(comando, env=_ambiente(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)

    def perguntar(self, texto: str, resposta: "Resposta") -> "Resposta":
        return perguntar(self, texto, resposta)

    def comando(self) -> list[str]:
        raise NotImplementedError

    def ler(self, evento: dict[str, Any], resposta: "Resposta") -> None:
        """Atualiza a resposta com uma linha de saída do programa."""
        raise NotImplementedError

    def explicar(self, erro: str) -> str:
        baixo = erro.lower()
        if any(p in baixo for p in ("not logged in", "/login", "unauthorized", "401", "no_credential", "login`", "sign in again")):
            return f"Sua conta do {self.nome} saiu. Entre de novo."
        if any(p in baixo for p in ("usage limit", "rate limit", "rate_limit", "429", "hit your limit", "limit reached", "quota")):
            return f"O limite do seu plano do {self.nome} acabou por agora. Continue a mesma conversa com outra IA."
        if any(p in baixo for p in ("overloaded", "529", "503", "connection", "network", "timed out", "stream disconnected", "enotfound")):
            return f"Não consegui falar com o {self.nome}. Confira a internet e tente de novo."
        resumo = " ".join(erro.split())[:240]
        return f"O {self.nome} não respondeu. Ele disse: {resumo}" if resumo else f"O {self.nome} fechou sem responder."


class Claude(Conexao):
    chave, nome, programa = "claude", "Claude", "claude"
    entrar_com = ("auth", "login")
    instalar = {"nt": "irm https://claude.ai/install.ps1 | iex", "posix": "curl -fsSL https://claude.ai/install.sh | bash"}
    pagina = "https://code.claude.com/docs/en/setup"
    precisa = "Precisa de um plano pago do Claude."

    def conta(self) -> str | None:
        dados = json.loads(self._rodar("auth", "status", "--json").stdout or "{}")
        if not dados.get("loggedIn"):
            return None
        return "plano" if str(dados.get("authMethod")).lower() in {"claude.ai", "oauth", "oauth_token", "subscription"} else "chave"

    def comando(self):
        # --safe-mode: sem CLAUDE.md, skills, plugins, hooks e MCP da pessoa. --tools "": sem ferramenta nenhuma.
        return ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages", "--tools", "", "--safe-mode",
                "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence", "--system-prompt", INSTRUCAO]

    def ler(self, evento, resposta):
        tipo = evento.get("type")
        if tipo == "stream_event":
            delta = (evento.get("event") or {}).get("delta") or {}
            if delta.get("type") == "text_delta":
                resposta.texto += delta.get("text") or ""
        elif tipo == "assistant":
            resposta.modelo = (evento.get("message") or {}).get("model") or resposta.modelo
        elif tipo == "result":
            if evento.get("is_error"):
                resposta.erro = f"{evento.get('api_error') or ''} {evento.get('api_error_status') or ''} {evento.get('result') or ''}".strip()
            else:
                resposta.texto = str(evento.get("result") or resposta.texto)
                resposta.completa = True


class ChatGPT(Conexao):
    chave, nome, programa = "chatgpt", "ChatGPT", "codex"
    entrar_com = ("login",)
    instalar = {"nt": "irm https://chatgpt.com/codex/install.ps1 | iex", "posix": "curl -fsSL https://chatgpt.com/codex/install.sh | sh"}
    pagina = "https://developers.openai.com/codex/quickstart?setup=cli"
    precisa = "Usa o Codex, programa oficial. Funciona até no plano grátis, com limite menor."

    def conta(self) -> str | None:
        resultado = self._rodar("login", "status")
        if resultado.returncode != 0:
            return None
        return "chave" if "api key" in (resultado.stdout + resultado.stderr).lower() else "plano"

    def comando(self):
        desligar = [parte for nome in ("shell_tool", "unified_exec", "view_image", "image_generation", "apps", "plugins", "browser_use", "computer_use") for parte in ("--disable", nome)]
        return ["exec", "--json", "--color", "never", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "-s", "read-only", "--web-search", "disabled", *desligar, "-"]

    def ler(self, evento, resposta):
        tipo = evento.get("type")
        if tipo == "item.completed" and (evento.get("item") or {}).get("type") == "agent_message":
            resposta.texto = "\n\n".join(p for p in (resposta.texto, evento["item"].get("text") or "") if p)
        elif tipo == "turn.completed":
            resposta.completa = True
        elif tipo == "turn.failed":
            resposta.erro = str((evento.get("error") or {}).get("message") or "")
        elif tipo == "error":
            # "Reconnecting... 2/5" também chega como erro; só vale se a resposta não vier.
            resposta.aviso = str(evento.get("message") or "")


CONEXOES: dict[str, Conexao] = {c.chave: c for c in (Claude(), ChatGPT())}


@dataclass
class Resposta:
    quem: str
    texto: str = ""
    modelo: str = ""
    erro: str = ""
    aviso: str = ""
    completa: bool = False
    parada: bool = False
    fim: bool = False
    inicio: float = field(default_factory=time.monotonic)
    processo: subprocess.Popen | None = None
    cancelar: Callable[[], None] | None = None
    #: Quando várias IAs trabalham juntas: a resposta de cada uma, e quem está juntando.
    partes: list["Resposta"] = field(default_factory=list)
    junta: str = ""
    apressada: bool = False

    def parar(self) -> None:
        self.parada = True
        if cancelar := self.cancelar:
            cancelar()
        if self.processo and self.processo.poll() is None:
            _matar(self.processo)


def _matar(processo: subprocess.Popen) -> None:
    """Mata o programa e os filhos dele (o instalado pelo npm roda por trás de um atalho)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(processo.pid)], capture_output=True, check=False, **_SEM_JANELA)
        else:
            os.killpg(processo.pid, 9)
    except OSError:
        processo.kill()


_ABERTOS: set[subprocess.Popen] = set()


@atexit.register
def fechar_tudo() -> None:
    """Fechar o NEXUS no meio de uma resposta não pode deixar programa rodando e gastando o plano."""
    for processo in list(_ABERTOS):
        if processo.poll() is None:
            _matar(processo)


def _linhas(processo: subprocess.Popen) -> Iterator[dict[str, Any]]:
    for linha in processo.stdout:
        try:
            evento = json.loads(linha.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            continue
        if isinstance(evento, dict):
            yield evento


def perguntar(conexao: Conexao, texto: str, resposta: Resposta) -> Resposta:
    """Roda a pergunta até o fim, enchendo `resposta` enquanto o texto chega. Levanta `Falha` se não deu."""
    caminho = conexao.caminho()
    if caminho is None:
        raise Falha(f"O programa do {conexao.nome} não está instalado.")
    if isinstance(conexao, ChatGPT):
        texto = f"{INSTRUCAO}\n\n{texto}"
    grupo = _SEM_JANELA if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryDirectory(prefix="nexus-", ignore_cleanup_errors=True) as vazia:
        try:
            processo = subprocess.Popen([caminho, *conexao.comando()], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, cwd=vazia, env=_ambiente(), **grupo)
        except OSError as erro:
            raise Falha(f"Não consegui abrir o programa do {conexao.nome}.") from erro
        resposta.processo = processo
        _ABERTOS.add(processo)
        if resposta.parada:
            _matar(processo)
        erros: list[bytes] = []
        leitor = threading.Thread(target=lambda: erros.extend(processo.stderr), daemon=True)
        leitor.start()
        estourou = threading.Event()
        relogio = threading.Timer(TEMPO_MAXIMO, lambda: (estourou.set(), _matar(processo)))
        relogio.daemon = True
        relogio.start()
        try:
            try:
                processo.stdin.write(texto.encode("utf-8"))
                processo.stdin.close()
            except OSError:
                pass  # fechou antes de ler: o motivo está na saída
            for evento in _linhas(processo):
                conexao.ler(evento, resposta)
            processo.wait()
            leitor.join(5)
        finally:
            relogio.cancel()
            if processo.poll() is None:
                _matar(processo)
            for fluxo in (processo.stdout, processo.stderr):
                fluxo.close()
            _ABERTOS.discard(processo)
    if resposta.parada:
        return resposta
    if estourou.is_set():
        raise Falha(f"O {conexao.nome} passou de {TEMPO_MAXIMO // 60} minutos sem terminar. Tente uma pergunta menor.")
    if not resposta.completa or not resposta.texto.strip():
        raise Falha(conexao.explicar(resposta.erro or resposta.aviso or b"".join(erros[-8:]).decode("utf-8", "replace")))
    return resposta
