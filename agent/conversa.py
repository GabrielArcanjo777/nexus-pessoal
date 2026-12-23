"""Uma conversa por vez, com várias IAs respondendo.

A conversa é do projeto, não da IA. Cada pergunta leva as anotações do assunto e o
que já foi dito, com o nome de quem respondeu; por isso dá para começar no Claude e
continuar no ChatGPT ou no Gemini sem explicar tudo de novo.
"""
from __future__ import annotations

import threading
from typing import Any

from .caderno import Caderno, _titulo
from .conexoes import Falha, Resposta
from .ias import NOMES, Ias
from .models import Entity

#: Letras da conversa que acompanham cada pergunta. O que passar disso sai do começo.
MAX_CONVERSA = 40_000
MAX_PERGUNTA = 60_000
CONFERIR = "Confira a última resposta. Diga o que está errado, o que falta e o que você faria diferente. Se estiver certa, diga só isso."


class Ocupada(ValueError):
    """Já tem uma resposta chegando nesta conversa."""


class Conversas:
    """`andando` guarda as respostas que estão chegando e é dividido entre as requisições."""

    def __init__(self, caderno: Caderno, andando: dict[str, Resposta], trava: threading.Lock, ias: Ias | None = None):
        self.caderno, self.storage = caderno, caderno.storage
        self.andando, self.trava = andando, trava
        self.ias = ias or Ias(caderno.storage.data_dir)

    @staticmethod
    def _escopo(slug: str) -> str:
        # Fora de `aop/`: conversa não é anotação e não entra na busca do projeto.
        return f"caderno/{slug}"

    def lista(self, slug: str) -> list[dict[str, Any]]:
        self.caderno._projeto(slug)
        return [{"id": c.id, "titulo": c.title, "data": c.created_at[:10]}
                for c in sorted(self.storage.list("session", scope=self._escopo(slug)), key=lambda c: c.created_at, reverse=True)]

    def _conversa(self, slug: str, conversa_id: str) -> Entity:
        conversa = self.storage.get(str(conversa_id))
        if conversa is None or conversa.kind != "session" or conversa.scope != self._escopo(slug):
            raise KeyError("Conversa não encontrada.")
        return conversa

    def mensagens(self, slug: str, conversa_id: str) -> list[dict[str, Any]]:
        conversa = self._conversa(slug, conversa_id)
        todas = [m for m in self.storage.list("message", scope=conversa.scope) if m.metadata.get("conversa") == conversa.id]
        return [{"id": m.id, "quem": m.metadata.get("quem", "eu"), "texto": m.body, "modelo": m.metadata.get("modelo", ""),
                 "notas": m.metadata.get("notas", []), "conferir": m.body == CONFERIR, "parada": bool(m.metadata.get("parada"))}
                for m in sorted(todas, key=lambda m: m.metadata.get("ordem", 0))]

    def ver(self, slug: str, conversa_id: str) -> dict[str, Any]:
        resposta = self.andando.get(self._conversa(slug, conversa_id).id)
        # Lido antes das mensagens: se a resposta terminar no meio, a tela só pergunta mais uma vez.
        andamento = resposta and {"quem": resposta.quem, "texto": resposta.texto, "fim": resposta.fim, "erro": resposta.erro if resposta.fim else ""}
        return {"id": conversa_id, "mensagens": self.mensagens(slug, conversa_id), "andamento": andamento}

    def _dizer(self, conversa: Entity, ordem: int, quem: str, texto: str, **mais) -> Entity:
        return self.caderno.estado.create("message", _titulo(texto), texto, scope=conversa.scope,
                                          metadata={"conversa": conversa.id, "ordem": ordem, "quem": quem, **mais})

    # --------------------------------------------------------------- perguntar
    def enviar(self, slug: str, quem: str, texto: str = "", *, conversa_id: str | None = None, conferir: bool = False,
               repetir: bool = False, com: list[str] | None = None, sem: list[str] | None = None) -> dict[str, Any]:
        """Guarda a pergunta e começa a resposta em segundo plano.

        `repetir` manda de novo a pergunta que ficou sem resposta, para a mesma IA ou para outra.
        """
        conexao = self.ias.pegar(quem)
        self.caderno._projeto(slug)
        texto = CONFERIR if conferir else str(texto or "").strip()
        conversa = self._conversa(slug, conversa_id) if conversa_id else None
        with self.trava:
            atual = self.andando.get(conversa.id) if conversa else None
            if atual and not atual.fim:
                raise Ocupada("Espere a resposta terminar ou aperte Parar.")
            antes = self.mensagens(slug, conversa.id) if conversa else []
            if repetir:
                if not antes or antes[-1]["quem"] != "eu":
                    raise ValueError("Não tem pergunta sem resposta.")
                texto = antes.pop()["texto"]
            elif conferir and not any(m["quem"] != "eu" for m in antes):
                raise ValueError("Ainda não tem resposta para conferir.")
            if not texto:
                raise ValueError("Escreva o que você quer fazer.")
            if len(texto) > MAX_PERGUNTA:
                raise ValueError("A pergunta é grande demais. Mande em partes.")
            prompt, notas = self.preparar(slug, texto, antes, com=com, sem=sem, assunto=not conferir)
            if conversa is None:
                conversa = self.caderno.estado.create("session", _titulo(texto), scope=self._escopo(slug), metadata={"caderno": slug})
            if not repetir:
                self._dizer(conversa, len(antes), "eu", texto, notas=notas)
            resposta = self.andando[conversa.id] = Resposta(quem)
        threading.Thread(target=self._responder, args=(conexao, prompt, resposta, conversa.id, len(antes) + 1), daemon=True).start()
        return self.ver(slug, conversa.id)

    def preparar(self, slug: str, texto: str, antes: list[dict[str, Any]], *, com=None, sem=None, assunto: bool = True) -> tuple[str, list[str]]:
        """O texto que vai para a IA: projeto, anotações do assunto, conversa até aqui e a pergunta."""
        redactor = self.storage.redactor
        texto = redactor.redact(texto)
        # "E com cartão?" sozinho não diz o assunto; a pergunta anterior diz.
        perguntas = [m["texto"] for m in antes if m["quem"] == "eu" and m["texto"] != CONFERIR][-1:]
        busca = " ".join([*perguntas, texto] if assunto else perguntas or [texto])
        escolhidas = {n["id"] for n in self.caderno.montar(slug, busca[-4000:], limite=3000, com=com, sem=sem)["escolhidas"]}
        notas = [n for n in self.caderno.notas(slug) if n["id"] in escolhidas]
        partes = [self.caderno._texto(self.caderno._projeto(slug), "", notas).strip()]
        if antes:
            falas, sobra, cortou = [], MAX_CONVERSA, False
            for mensagem in reversed(antes):
                nome = "Eu" if mensagem["quem"] == "eu" else NOMES.get(mensagem["quem"], "Outra IA")
                fala = f"### {nome}\n{mensagem['texto']}"
                if len(fala) > sobra:
                    cortou = True
                    if not falas:  # a última resposta sempre vai, nem que seja só o fim dela
                        falas.append(f"### {nome}\n[...] {mensagem['texto'][-sobra:]}")
                    break
                falas.append(fala)
                sobra -= len(fala)
            partes.append("## Conversa até aqui" + ("\n(o começo ficou de fora por tamanho)" if cortou else ""))
            partes += reversed(falas)
        partes.append("## O que eu quero agora\n" + texto)
        if any(n["tipo"] == "decisao" and not n["feita"] for n in notas):
            partes.append("Respeite o que já foi decidido. Se achar que uma decisão precisa mudar, diga qual e por quê.")
        return "\n\n".join(partes) + "\n", [n["id"] for n in notas]

    def _responder(self, conexao, prompt: str, resposta: Resposta, conversa_id: str, ordem: int) -> None:
        try:
            conexao.perguntar(prompt, resposta)
            erro = ""
        except Falha as falha:
            erro = str(falha)
        except Exception:  # noqa: BLE001 - a tela está esperando: sem isto ela esperaria para sempre
            erro = f"Algo falhou ao falar com o {conexao.nome}. Tente de novo."
        try:
            if not erro and resposta.texto.strip():
                with self.storage.reopen() as banco:
                    outra = Conversas(Caderno(banco), self.andando, self.trava, self.ias)
                    outra._dizer(banco.get(conversa_id), ordem, conexao.chave, resposta.texto.strip(), modelo=resposta.modelo, parada=resposta.parada)
        except Exception:  # noqa: BLE001
            erro = "A resposta chegou, mas não consegui guardar. Copie antes de sair."
        resposta.erro = erro
        resposta.fim = True

    def parar(self, slug: str, conversa_id: str) -> dict[str, Any]:
        resposta = self.andando.get(self._conversa(slug, conversa_id).id)
        if resposta and not resposta.fim:
            resposta.parar()
        return {"ok": True}
