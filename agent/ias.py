"""As IAs que a pessoa pode ligar no NEXUS.

- Claude e ChatGPT: pelo programa oficial, com a conta da pessoa (`conexoes.py`).
- Gemini, DeepSeek, Qwen, Grok e OpenRouter: pela API oficial, com a chave da pessoa.
- Ollama: modelos abertos rodando no próprio computador, sem chave.

A chave fica cifrada fora do banco (DPAPI no Windows, cofre Fernet nos outros) e só sai
daqui no cabeçalho da requisição para o endereço da própria empresa, que é fixo no código.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import conexoes
from .conexoes import CONEXOES, INSTRUCAO, Conexao, Falha, Resposta

DE_FABRICA = ("claude", "chatgpt", "openrouter")
MAX_RESPOSTA = 2_000_000
MAX_LINHA = 4_000_000
UM_DIA = 86_400
#: Modelos que não conversam: imagem, voz, busca e afins aparecem na mesma lista.
_NAO_CONVERSA = re.compile(r"embed|image|imagen|tts|audio|speech|voice|live|veo|lyria|video|aqa|whisper|rerank|ocr|asr|realtime"
                           r"|robotics|computer-use|moderation|guard|transl|-mt-|(^|/)(wan|cosyvoice|paraformer)", re.I)


class Chaves:
    """Guarda a chave de cada IA cifrada. A chave nunca volta para a tela."""

    def __init__(self, pasta: Path):
        self.pasta = Path(pasta)

    def _windows(self):
        from .credentials import CredentialStore
        return CredentialStore(self.pasta / "credentials")

    def _cofre(self):
        from .integration_center import SecretVault
        return SecretVault(self.pasta / "secrets")

    def _arquivo(self, ia: str) -> Path:
        return self.pasta / "secrets" / f"ia-{ia}.sealed"

    def guardar(self, ia: str, valor: str) -> None:
        if sys.platform == "win32":
            self._windows().set(ia, valor)
            return
        lacrado = self._cofre().seal(valor)
        destino = self._arquivo(ia)
        provisorio = destino.with_suffix(".tmp")
        provisorio.unlink(missing_ok=True)
        with os.fdopen(os.open(provisorio, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as saida:
            saida.write(lacrado)
        os.replace(provisorio, destino)

    def tem(self, ia: str) -> bool:
        return self._windows().has(ia) if sys.platform == "win32" else self._arquivo(ia).is_file()

    def ler(self, ia: str) -> str | None:
        if sys.platform == "win32":
            return self._windows().get(ia)
        arquivo = self._arquivo(ia)
        return self._cofre().open(arquivo.read_text(encoding="ascii")) if arquivo.is_file() else None

    def apagar(self, ia: str) -> None:
        if sys.platform == "win32":
            self._windows().delete(ia)
        else:
            self._arquivo(ia).unlink(missing_ok=True)


class Ajustes:
    """`ias.json`: quais IAs aparecem e o modelo de cada uma. Nada secreto mora aqui."""

    def __init__(self, pasta: Path):
        self.arquivo = Path(pasta) / "ias.json"
        self.trava = threading.RLock()

    def tudo(self) -> dict[str, Any]:
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return dados if isinstance(dados, dict) else {}

    def de(self, ia: str) -> dict[str, Any]:
        dados = self.tudo().get(ia)
        return dados if isinstance(dados, dict) else {}

    def mudar(self, ia: str, **novos: Any) -> None:
        with self.trava:
            self.gravar({**self.tudo(), ia: {**self.de(ia), **novos}})

    def gravar(self, dados: dict[str, Any]) -> None:
        with self.trava:
            provisorio = self.arquivo.with_suffix(".tmp")
            provisorio.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(provisorio, self.arquivo)


# ------------------------------------------------------------------------- rede
def _certificados() -> ssl.SSLContext:
    """O executável empacotado procura os certificados na pasta de quem o montou; aqui valem os do sistema."""
    contexto = ssl.create_default_context()
    if os.name != "nt" and not contexto.cert_store_stats()["x509_ca"]:
        for lugar in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
            if os.path.isfile(lugar):
                contexto.load_verify_locations(lugar)
                break
    return contexto


def _conectar(url: str, segundos: float) -> tuple[http.client.HTTPConnection, str]:
    partes = urllib.parse.urlsplit(url)
    if partes.scheme == "http":  # só o Ollama, nesta máquina
        return http.client.HTTPConnection(partes.hostname, partes.port, timeout=segundos), partes.path
    proxy = None if urllib.request.proxy_bypass(partes.hostname) else urllib.request.getproxies().get("https")
    if proxy:
        meio = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        conexao = http.client.HTTPSConnection(meio.hostname, meio.port or 8080, timeout=segundos, context=_certificados())
        conexao.set_tunnel(partes.hostname, partes.port or 443)
    else:
        conexao = http.client.HTTPSConnection(partes.hostname, partes.port, timeout=segundos, context=_certificados())
    return conexao, partes.path


def _mensagem(corpo: bytes) -> str:
    """O motivo do erro, em qualquer um dos formatos que as empresas usam."""
    try:
        dados = json.loads(corpo)
    except ValueError:
        return ""
    if isinstance(dados, list):
        dados = dados[0] if dados else {}
    erro = dados.get("error", dados) if isinstance(dados, dict) else dados
    return str(erro.get("message") or erro.get("code") or "") if isinstance(erro, dict) else str(erro)


class _Recusou(Exception):
    def __init__(self, status: int, motivo: str):
        super().__init__(motivo)
        self.status, self.motivo = status, motivo


def _ordem(modelo: str) -> list[tuple[int, int, str]]:
    """`x-3.10` vem depois de `x-3.9`."""
    return [(1, int(p), "") if p.isdigit() else (0, 0, p) for p in re.split(r"(\d+)", modelo) if p]


def _sem_rascunho(texto: str) -> str:
    """Alguns modelos abertos escrevem o raciocínio entre <think> antes da resposta."""
    return re.sub(r"\A\s*<think>.*?(</think>\s*|\Z)", "", texto, flags=re.S) if texto.lstrip()[:7] == "<think>" else texto


class PorApi(Conexao):
    """IA que responde por HTTP: a pergunta sai, a resposta chega em pedaços."""

    tipo = "chave"

    def __init__(self, chave: str, nome: str, *, enderecos: tuple[str, ...], prefere: tuple[str, ...] = (), pagina: str = "",
                 precisa: str = "", destino: str = "", testar: str = "/models", reserva: tuple[str, ...] = (), familia: str = ""):
        self.chave, self.nome, self.enderecos, self.prefere = chave, nome, enderecos, prefere
        self.pagina, self.precisa, self.destino, self.testar, self.reserva = pagina, precisa, destino, testar, reserva
        #: Como os modelos desta empresa começam no OpenRouter.
        self.familia = familia
        self.ponte: PorApi | None = None
        self.ajustes: Ajustes | None = None
        self.chaves: Chaves | None = None

    def pela_ponte(self) -> bool:
        """Sem chave própria, usa o login do OpenRouter que a pessoa já fez."""
        return bool(self.ponte and not self.chaves.tem(self.chave) and self.ponte.valendo() and self.ponte.da_familia(self.familia))

    def da_familia(self, familia: str) -> list[str]:
        return [m for m in self.modelos() if m.startswith(familia)]

    def valendo(self) -> bool:
        return self.chaves.tem(self.chave) and not self.ajustes.de(self.chave).get("recusada")

    # -------------------------------------------------------------- situação
    def situacao(self) -> dict[str, Any]:
        if self.pela_ponte():
            return {"chave": self.chave, "nome": self.nome, "tipo": "ponte", "estado": "pronto", "conta": None, "precisa": self.precisa,
                    "pagina": self.pagina, "destino": self.destino, "modelo": self.modelo(), "modelos": self.modelos()}
        ajuste = self.ajustes.de(self.chave)
        pronta = self.valendo()
        if pronta and time.time() - float(ajuste.get("visto") or 0) > UM_DIA:
            try:
                self._guardar_modelos(self._listar(self._segredo(), ajuste["endereco"], 5))
            except (_Recusou, Falha, OSError, KeyError, http.client.HTTPException):
                pass  # fica a lista de ontem
        return {"chave": self.chave, "nome": self.nome, "tipo": self.tipo, "estado": "pronto" if pronta else "chave", "conta": None, "precisa": self.precisa,
                "pagina": self.pagina, "destino": self.destino, "modelo": self.modelo(), "modelos": self.modelos()}

    def modelos(self) -> list[str]:
        if self.pela_ponte():
            return self.ponte.da_familia(self.familia)
        lista = self.ajustes.de(self.chave).get("modelos")
        return [m for m in lista if isinstance(m, str)] if isinstance(lista, list) else []

    def modelo(self) -> str:
        """O escolhido pela pessoa; sem escolha, o mais novo da linha rápida de cada empresa."""
        modelos, escolhido = self.modelos(), self.ajustes.de(self.chave).get("modelo")
        if escolhido in modelos:
            return escolhido
        # Pelo OpenRouter, o primeiro modelo é um grátis quando a empresa tem.
        gratis = [m for m in modelos if m.endswith(":free")] if self.pela_ponte() else []
        for lista in (gratis, modelos):
            for padrao in self.prefere:
                achados = [m for m in lista if re.search(padrao, m.split("/", 1)[-1].removesuffix(":free") if self.familia else m)]
                if achados:
                    return max(achados, key=_ordem)
            if lista:
                return lista[0]
        return ""

    def escolher(self, modelo: str) -> None:
        if modelo not in self.modelos():
            raise ValueError("Esse modelo não está na lista.")
        self.ajustes.mudar(self.chave, modelo=modelo)

    # ----------------------------------------------------------------- chave
    def _segredo(self) -> str:
        try:
            segredo = self.chaves.ler(self.chave)
        except Exception as erro:  # noqa: BLE001 - cofre trancado, arquivo de outra máquina
            raise Falha(f"Não consegui abrir a chave do {self.nome} neste computador. Cole a chave de novo.") from erro
        if not segredo:
            raise Falha(f"Falta a chave do {self.nome}.")
        return segredo

    def conectar(self, segredo: str) -> None:
        """Confere a chave com a empresa antes de guardar."""
        segredo = segredo.strip()
        if not re.fullmatch(r"[\x21-\x7e]{8,4096}", segredo):
            raise ValueError("Cole a chave inteira, sem espaço.")
        recusa: Falha | None = None
        for endereco in self.enderecos:  # o Qwen tem um endereço por região, e a chave só vale na dela
            try:
                if self.testar != "/models":
                    self._pedir("GET", endereco + self.testar, segredo, 20)
                modelos = self._listar(segredo, endereco, 20)
            except _Recusou as erro:
                recusa = Falha(self._traduzir(erro.status, erro.motivo, segredo))
                if self._chave_ruim(erro.status, erro.motivo):
                    continue
                raise recusa from None
            except (OSError, http.client.HTTPException) as erro:
                raise Falha(f"Não consegui falar com o {self.nome}. Confira a internet e tente de novo.") from erro
            try:
                self.chaves.guardar(self.chave, segredo)
            except Exception as erro:  # noqa: BLE001
                raise Falha("Não consegui guardar a chave com segurança neste computador. Nada foi gravado.") from erro
            self.ajustes.mudar(self.chave, endereco=endereco, recusada=False)
            self._guardar_modelos(modelos)
            return
        raise recusa

    def entrar(self) -> None:
        raise ValueError(f"O {self.nome} não tem login por aqui. Cole a sua chave.")

    def esquecer(self) -> None:
        self.chaves.apagar(self.chave)
        self.ajustes.mudar(self.chave, modelos=[], modelo=None, visto=0, recusada=False)

    def _guardar_modelos(self, modelos: list[str]) -> None:
        self.ajustes.mudar(self.chave, modelos=modelos, visto=int(time.time()))

    # ------------------------------------------------------------------ rede
    def _pedir(self, metodo: str, url: str, segredo: str, segundos: float, corpo: dict[str, Any] | None = None) -> Any:
        conexao, caminho = _conectar(url, segundos)
        try:
            conexao.request(metodo, caminho, json.dumps(corpo).encode() if corpo else None, self._cabecalhos(segredo))
            resposta = conexao.getresponse()
            lido = resposta.read(20_000_000)
            if resposta.status != 200:
                raise _Recusou(resposta.status, _mensagem(lido))
            return json.loads(lido)
        except ValueError as erro:
            raise _Recusou(502, "resposta que não entendi") from erro
        finally:
            conexao.close()

    @staticmethod
    def _cabecalhos(segredo: str) -> dict[str, str]:
        return {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "NEXUS",
                **({"Authorization": "Bearer " + segredo} if segredo else {})}

    def _listar(self, segredo: str, endereco: str, segundos: float) -> list[str]:
        try:
            dados = self._pedir("GET", endereco + "/models", segredo, segundos)
        except _Recusou as erro:
            if erro.status == 404 and self.reserva:
                return list(self.reserva)
            raise
        linhas = dados.get("data") if isinstance(dados, dict) else None
        ids = {str(m["id"]).removeprefix("models/") for m in linhas or [] if isinstance(m, dict) and m.get("id")}
        return sorted((m for m in ids if not _NAO_CONVERSA.search(m)), key=lambda m: (not m.endswith(("/free", ":free")), m))[:600] or list(self.reserva)

    def _preparar(self, texto: str) -> tuple[str, str, dict[str, Any]]:
        dona = self.ponte if self.pela_ponte() else self
        segredo, modelo = dona._segredo(), self.modelo()
        if not modelo:
            raise Falha(f"Nenhum modelo do {self.nome} está liberado para a sua chave.")
        return self.ajustes.de(dona.chave).get("endereco", dona.enderecos[0]) + "/chat/completions", segredo, {
            "model": modelo, "stream": True, "messages": [{"role": "system", "content": INSTRUCAO}, {"role": "user", "content": texto}]}

    def _ler(self, resposta_http: http.client.HTTPResponse) -> Iterator[dict[str, Any]]:
        """Cada linha `data:` é um pedaço; linha com `:` na frente é só a empresa avisando que está viva."""
        while linha := resposta_http.readline(MAX_LINHA):
            linha = linha.strip()
            if not linha.startswith(b"data:"):
                continue
            dado = linha[5:].strip()
            if dado == b"[DONE]":
                yield {"fim": True}
                return
            try:
                pedaco = json.loads(dado)
            except ValueError:
                continue
            if not isinstance(pedaco, dict):
                continue
            if pedaco.get("error"):
                codigo = str(pedaco["error"].get("code")) if isinstance(pedaco["error"], dict) else ""
                raise _Recusou(int(codigo) if codigo.isdigit() else 502, _mensagem(dado))
            for escolha in (pedaco.get("choices") or [])[:1]:
                yield {"texto": (escolha.get("delta") or {}).get("content") or "", "fim": bool(escolha.get("finish_reason")),
                       "motivo": escolha.get("finish_reason"), "modelo": pedaco.get("model")}

    def perguntar(self, texto: str, resposta: Resposta) -> Resposta:
        """A rede roda numa linha à parte: parar e o tempo máximo valem na hora, mesmo com a leitura presa.

        No Windows, cortar a conexão não acorda quem está lendo dela; esperar por isso
        deixaria o botão Parar sem efeito.
        """
        url, segredo, corpo = self._preparar(texto)
        if resposta.temperatura is not None:
            (corpo["options"] if "options" in corpo else corpo)["temperature"] = resposta.temperatura
        dona = self.ponte if self.pela_ponte() else self
        resposta.modelo = corpo["model"]
        acordar, cortou, saida = threading.Event(), threading.Event(), {}
        conexao, caminho = _conectar(url, 300)

        def cortar() -> None:
            cortou.set()
            acordar.set()
            if tomada := saida.get("tomada"):
                try:
                    socket.socket.shutdown(tomada, socket.SHUT_RDWR)  # avisa a empresa para parar de gerar
                except OSError:
                    pass

        def conversar(conexao=conexao) -> None:
            try:
                try:
                    saida["motivo"] = self._conversar(conexao, caminho, corpo, segredo, resposta, saida, cortou)
                except _Recusou as erro:
                    if "temperature" not in corpo or erro.status not in (400, 422) or "temperature" not in erro.motivo.lower() or cortou.is_set():
                        raise
                    # Alguns modelos só aceitam a temperatura deles: responder vale mais que insistir.
                    corpo.pop("temperature")
                    conexao.close()
                    conexao, _ = _conectar(url, 300)
                    saida["motivo"] = self._conversar(conexao, caminho, corpo, segredo, resposta, saida, cortou)
            except Exception as erro:  # noqa: BLE001 - quem espera decide o que dizer
                saida["erro"] = erro
            finally:
                conexao.close()
                acordar.set()

        resposta.cancelar = cortar
        if not resposta.parada:
            threading.Thread(target=conversar, daemon=True).start()
            acordar.wait(conexoes.TEMPO_MAXIMO)
        if not acordar.is_set():
            cortar()
            raise Falha(f"O {self.nome} passou de {conexoes.TEMPO_MAXIMO // 60} minutos sem terminar. Tente uma pergunta menor.")
        resposta.cancelar = None
        if resposta.parada:
            return resposta
        erro = saida.get("erro")
        if isinstance(erro, _Recusou):
            if self._chave_ruim(erro.status, erro.motivo):
                self.ajustes.mudar(dona.chave, recusada=True)
            raise Falha(self._traduzir(erro.status, erro.motivo, segredo, dona is not self)) from None
        if isinstance(erro, Falha):
            raise erro
        if not resposta.completa:
            if erro is None or isinstance(erro, (OSError, http.client.HTTPException, ValueError)):
                raise Falha(self._sem_conexao(resposta)) from erro
            raise erro
        if not resposta.texto.strip():
            raise Falha(f"O {self.nome} não quis responder essa pergunta." if saida.get("motivo") == "content_filter" else f"O {self.nome} terminou sem escrever nada. Tente de novo ou troque de modelo.")
        if saida.get("motivo") == "length":
            resposta.texto += "\n\n(A resposta parou aqui: chegou no limite do modelo.)"
        return resposta

    def _conversar(self, conexao, caminho: str, corpo: dict[str, Any], segredo: str, resposta: Resposta, saida: dict[str, Any], cortou: threading.Event) -> str:
        """Manda a pergunta e enche `resposta`. Devolve o motivo do fim."""
        conexao.connect()
        saida["tomada"] = conexao.sock
        if cortou.is_set():
            return ""
        conexao.request("POST", caminho, json.dumps(corpo).encode(), self._cabecalhos(segredo))
        chegou = conexao.getresponse()
        if chegou.status != 200:
            raise _Recusou(chegou.status, _mensagem(chegou.read(100_000)))
        bruto, motivo = "", ""
        for pedaco in self._ler(chegou):
            if cortou.is_set():
                break
            bruto += pedaco.get("texto") or ""
            resposta.texto = _sem_rascunho(bruto)
            resposta.modelo = pedaco.get("modelo") or resposta.modelo
            motivo = pedaco.get("motivo") or motivo
            if pedaco["fim"]:
                resposta.completa = True
            if len(bruto) > MAX_RESPOSTA:
                raise Falha(f"A resposta do {self.nome} não para de crescer. Interrompi.")
        return motivo

    # ----------------------------------------------------------------- erros
    def _sem_conexao(self, resposta: Resposta) -> str:
        return (f"A conexão com o {self.nome} caiu no meio da resposta. Tente de novo." if resposta.texto
                else f"Não consegui falar com o {self.nome}. Confira a internet e tente de novo.")

    @staticmethod
    def _chave_ruim(status: int, motivo: str) -> bool:
        return status == 401 or (status in (400, 403) and bool(re.search(r"api.?key|credential|authenticat", motivo, re.I)))

    def _traduzir(self, status: int, motivo: str, segredo: str, ponte: bool = False) -> str:
        baixo = motivo.lower()
        if self._chave_ruim(status, motivo):
            return f"O {self.nome} não aceitou a chave. Confira se copiou inteira ou crie outra."
        if "data policy" in baixo:
            return "O OpenRouter só usa este modelo grátis se você deixar. Libere em openrouter.ai/settings/privacy ou escolha outro modelo."
        if status == 403 and re.search(r"moderat|flagged|blocked", baixo):
            return f"O {self.nome} não quis responder essa pergunta."
        if status in (402, 403) and (self.chave == "openrouter" or ponte):
            return "O OpenRouter está sem crédito para este modelo. Escolha um que termina em free ou ponha crédito lá."
        if status == 402 or "insufficient" in baixo or "arrearage" in baixo or "credits" in baixo:
            return f"Acabou o crédito da sua conta no {self.nome}. Continue a mesma conversa com outra IA."
        if status == 429 or "quota" in baixo:
            return f"O limite do {self.nome} acabou por agora. Espere um pouco ou continue a mesma conversa com outra IA."
        if status == 413 or (status == 400 and re.search(r"context|too long|maximum.*token|token.*(limit|exceed)", baixo)):
            return f"A conversa ficou grande demais para este modelo do {self.nome}. Comece uma nova ou troque de modelo."
        if status == 404:
            return f"Este modelo do {self.nome} não está liberado para você. Escolha outro."
        if status >= 500 and not motivo:
            return f"O {self.nome} está fora do ar agora. Tente de novo daqui a pouco."
        resumo = " ".join((motivo.replace(segredo, "***") if segredo else motivo).split())[:200]
        return f"O {self.nome} não respondeu. Ele disse: {resumo}" if resumo else f"O {self.nome} recusou a pergunta (erro {status})."


class OpenRouter(PorApi):
    """Além da chave, tem login: a pessoa autoriza no site e a chave chega sozinha (OAuth com PKCE)."""

    LOGIN = "https://openrouter.ai/auth"
    VALIDADE = 600

    def __init__(self, *args, **mais):
        super().__init__(*args, **mais)
        self._pedidos: dict[str, tuple[str, float]] = {}
        self._trava = threading.Lock()

    def situacao(self):
        return {**super().situacao(), "login": True}

    def pedir_login(self, casa: str) -> str:
        """O endereço que a pessoa abre. O código do retorno só serve para quem tem o segredo guardado aqui."""
        volta, segredo = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        desafio = base64.urlsafe_b64encode(hashlib.sha256(segredo.encode()).digest()).rstrip(b"=").decode()
        with self._trava:
            agora = time.monotonic()
            self._pedidos = {v: p for v, p in self._pedidos.items() if p[1] > agora}
            self._pedidos[volta] = (segredo, agora + self.VALIDADE)
        return self.LOGIN + "?" + urllib.parse.urlencode({"callback_url": f"{casa}/volta/{volta}", "code_challenge": desafio,
                                                          "code_challenge_method": "S256", "key_label": "NEXUS"})

    def receber_login(self, volta: str, codigo: str) -> None:
        with self._trava:
            segredo, vence = self._pedidos.pop(volta, ("", 0.0))
        if not segredo or time.monotonic() > vence:
            raise Falha("Este login venceu ou já foi usado. Volte ao NEXUS e clique em Entrar de novo.")
        if not codigo:
            raise Falha("O OpenRouter não autorizou. Volte ao NEXUS e tente de novo.")
        try:
            dados = self._pedir("POST", self.enderecos[0] + "/auth/keys", "", 20, {"code": codigo, "code_verifier": segredo, "code_challenge_method": "S256"})
        except _Recusou as erro:
            raise Falha("O OpenRouter não aceitou este login. Volte ao NEXUS e clique em Entrar de novo.") from erro
        except (OSError, http.client.HTTPException) as erro:
            raise Falha("Não consegui falar com o OpenRouter. Confira a internet e tente de novo.") from erro
        self.conectar(str(dados.get("key") or "") if isinstance(dados, dict) else "")


class Ollama(PorApi):
    """Modelos abertos no próprio computador. Nada sai da máquina."""

    tipo = "local"
    #: Letras por token, com folga; a janela padrão do Ollama cortaria a conversa sem avisar.
    LETRAS = 3

    def situacao(self) -> dict[str, Any]:
        modelos, estado = [], "abrir"
        try:
            modelos = self._listar("", self.enderecos[0], 2)
            estado = "pronto" if modelos else "baixar"
            if modelos != self.modelos():
                self._guardar_modelos(modelos)
        except (_Recusou, OSError, http.client.HTTPException):
            pass
        return {"chave": self.chave, "nome": self.nome, "tipo": self.tipo, "estado": estado, "conta": None, "precisa": self.precisa, "pagina": self.pagina,
                "destino": self.destino, "instalar": "ollama pull qwen3:8b", "modelo": self.modelo() if modelos else "", "modelos": modelos}

    def _listar(self, segredo, endereco, segundos):
        linhas = self._pedir("GET", endereco + "/api/tags", "", segundos).get("models") or []
        # Os modelos "cloud" do Ollama rodam na internet: aqui só entra o que fica no computador.
        return sorted(str(m["name"]) for m in linhas if m.get("name") and not m.get("remote_host")
                      and not str(m["name"]).endswith("cloud") and not _NAO_CONVERSA.search(str(m["name"])))

    def _segredo(self) -> str:
        return ""

    def _preparar(self, texto):
        modelo = self.modelo()
        if not modelo:
            raise Falha("Baixe um modelo no Ollama primeiro.")
        if len(texto) > (32768 - 2048) * self.LETRAS:  # passar disso, o Ollama cortaria o começo sem avisar
            raise Falha("A conversa ficou grande demais para o Ollama. Comece uma nova ou use outra IA.")
        janela = min(max(-(-(len(texto) // self.LETRAS + 2048) // 4096) * 4096, 8192), 32768)
        return self.enderecos[0] + "/api/chat", "", {"model": modelo, "stream": True, "options": {"num_ctx": janela},
                                                     "messages": [{"role": "system", "content": INSTRUCAO}, {"role": "user", "content": texto}]}

    def _ler(self, resposta_http):
        while linha := resposta_http.readline(MAX_LINHA):
            try:
                pedaco = json.loads(linha)
            except ValueError:
                continue
            if pedaco.get("error"):
                raise _Recusou(500, str(pedaco["error"]))
            yield {"texto": (pedaco.get("message") or {}).get("content") or "", "fim": bool(pedaco.get("done")), "motivo": pedaco.get("done_reason")}

    def _sem_conexao(self, resposta):
        return "O Ollama fechou no meio da resposta. Abra de novo." if resposta.texto else "O Ollama não está aberto. Abra o programa e tente de novo."


def _por_api() -> tuple[PorApi, ...]:
    return (
        PorApi("gemini", "Gemini", enderecos=("https://generativelanguage.googleapis.com/v1beta/openai",), familia="google/gemini",
               prefere=(r"^gemini-flash-latest$", r"^gemini-[\d.]+-flash$", r"flash"), pagina="https://aistudio.google.com/apikey",
               precisa="Tem cota grátis com a sua conta Google.",
               destino="As perguntas vão para o Google. Na cota grátis, ele pode usar o que você manda para melhorar os produtos dele."),
        PorApi("deepseek", "DeepSeek", enderecos=("https://api.deepseek.com",), familia="deepseek/",
               prefere=(r"^deepseek-flash$", r"flash", r"^deepseek"), pagina="https://platform.deepseek.com/api_keys",
               precisa="Cobra por uso, com crédito pré-pago.", destino="As perguntas vão para os servidores da DeepSeek, na China."),
        PorApi("qwen", "Qwen", enderecos=("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "https://dashscope-us.aliyuncs.com/compatible-mode/v1",
                                          "https://dashscope.aliyuncs.com/compatible-mode/v1"),
               familia="qwen/", prefere=(r"^qwen-plus$", r"^qwen[\d.]+-plus$", r"^qwen"), pagina="https://modelstudio.console.alibabacloud.com/",
               precisa="Cobra por uso, na conta da Alibaba Cloud.", destino="As perguntas vão para a Alibaba, na região da sua chave.",
               reserva=("qwen-plus", "qwen-max", "qwen-flash")),
        PorApi("grok", "Grok", enderecos=("https://api.x.ai/v1",), familia="x-ai/grok", prefere=(r"^grok-[\d.]+$", r"^grok"), pagina="https://console.x.ai/",
               precisa="Cobra por uso, na conta da xAI.", destino="As perguntas vão para a xAI."),
        OpenRouter("openrouter", "OpenRouter", enderecos=("https://openrouter.ai/api/v1",), prefere=(r"^openrouter/free$", r":free$"),
               pagina="https://openrouter.ai/settings/keys", testar="/key", precisa="Um login liga Gemini, DeepSeek, Qwen, Grok e outros. Tem modelos grátis, com limite por dia.",
               destino="As perguntas passam pelo OpenRouter e vão para a empresa do modelo escolhido."),
        Ollama("ollama", "Ollama", enderecos=("http://127.0.0.1:11434",), prefere=(r"^qwen",), pagina="https://ollama.com/download",
               precisa="Roda Qwen, DeepSeek e outros no seu computador. Grátis e sem chave.", destino="Nada sai do computador."),
    )


#: Nome de cada IA, inclusive das desligadas: conversa antiga continua dizendo quem respondeu.
JUNTAS = "juntas"
NOMES: dict[str, str] = {c.chave: c.nome for c in (*CONEXOES.values(), *_por_api())}


class Ias:
    """Todas as IAs e a escolha da pessoa sobre quais aparecem."""

    def __init__(self, pasta: str | os.PathLike[str]):
        self.ajustes, chaves = Ajustes(Path(pasta)), Chaves(Path(pasta))
        self.todas: dict[str, Conexao] = dict(CONEXOES)
        for conexao in _por_api():
            conexao.ajustes, conexao.chaves = self.ajustes, chaves
            self.todas[conexao.chave] = conexao
        for conexao in self.todas.values():
            if getattr(conexao, "familia", ""):
                conexao.ponte = self.todas["openrouter"]

    def ligadas(self) -> list[str]:
        escolha = self.ajustes.tudo().get("ligadas")
        return [c for c in self.todas if c in (escolha if isinstance(escolha, list) else DE_FABRICA)]

    def ligar(self, chave: str, ligada: bool) -> None:
        self.pegar(chave)
        with self.ajustes.trava:
            agora = {*self.ligadas(), chave} if ligada else {*self.ligadas()} - {chave}
            self.ajustes.gravar({**self.ajustes.tudo(), "ligadas": [c for c in self.todas if c in agora]})

    def temperatura(self, chave: str) -> float | None:
        """De 0 a 1, ou None quando a pessoa deixou no padrão da empresa."""
        valor = self.ajustes.de(chave).get("temperatura")
        return min(max(float(valor), 0.0), 1.0) if isinstance(valor, (int, float)) and not isinstance(valor, bool) else None

    def esquentar(self, chave: str, valor: Any) -> None:
        self.pegar(chave)
        if valor is not None and (isinstance(valor, bool) or not isinstance(valor, (int, float)) or not 0 <= valor <= 1):
            raise ValueError("A temperatura vai de 0 a 1.")
        self.ajustes.mudar(chave, temperatura=valor)

    def pegar(self, chave: str) -> Conexao:
        conexao = self.todas.get(chave)
        if conexao is None:
            raise ValueError("Escolha uma das IAs da lista.")
        return conexao

    def com_chave(self, chave: str) -> PorApi:
        conexao = self.pegar(chave)
        if not isinstance(conexao, PorApi) or conexao.tipo != "chave":
            raise ValueError("Essa IA não usa chave.")
        return conexao

    def situacao(self) -> list[dict[str, Any]]:
        """Só confere as ligadas: perguntar para as outras seria demora à toa."""
        ligadas = self.ligadas()

        def ver(conexao: Conexao) -> dict[str, Any]:
            if conexao.chave not in ligadas:
                return {"chave": conexao.chave, "nome": conexao.nome, "ligada": False, "precisa": conexao.precisa, "estado": ""}
            return {**conexao.situacao(), "ligada": True, "temperatura": self.temperatura(conexao.chave), "por_escrito": not isinstance(conexao, PorApi)}

        with ThreadPoolExecutor(len(self.todas)) as juntas:
            return list(juntas.map(ver, self.todas.values()))


__all__ = ["Ias", "JUNTAS", "NOMES", "PorApi", "OpenRouter", "Ollama"]
