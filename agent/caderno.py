"""O NEXUS do dia a dia: anotações por projeto e o contexto pronto para colar em qualquer IA.

Usa o mesmo banco e a mesma busca do painel completo. Aqui ficam as regras:

- `montar` escolhe quais anotações respondem a um pedido, dentro de um limite;
- `parecidas` acha a decisão antiga que a nova repete ou troca;
- `extrair` separa, de uma resposta colada, o que é decisão, tarefa, problema ou informação;
- `ler_conversas` abre a exportação do ChatGPT e do Claude.
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from .aop import project_contract_path, project_registry
from .documentos import Documentos
from .governance import Redactor
from .importers.base import iso
from .importers.pipeline import ImportPipeline
from .memory import MemoryService
from .models import Entity
from .retrieval import HybridRetriever, LocalSemanticEmbedding, fold, project_scope, tokens
from .skills import Skills
from .state import StateEngine
from .storage import Storage

#: tipo na tela -> tipo no banco. Requisito, preferência e estado vêm do painel completo.
TIPOS = {"decisao": "decision", "tarefa": "task", "problema": "bug", "informacao": "fact"}
_DO_BANCO = {"decision": "decisao", "task": "tarefa", "bug": "problema", "fact": "informacao",
             "requirement": "decisao", "preference": "informacao", "state": "informacao"}
FECHADAS = {"completed", "resolved"}
OCULTAS = {"deleted", "orphaned", "rejected", "superseded", "outdated"}
TITULOS = {"decisao": "Já decidido", "problema": "Problemas em aberto", "tarefa": "A fazer",
           "informacao": "O que você precisa saber", "feito": "Já feito"}
MAX_TEXTO = 8000
MAX_COLADO = 200_000
MAX_ABERTO = 1 << 30  # conversas já descompactadas; texto comprime umas 10 vezes, bomba comprime mil
#: Abaixo disto a anotação não fala do assunto do pedido.
RELEVANTE = 0.16
#: Tokens para decisões que a busca não ligou ao pedido.
DECISOES_EXTRAS = 600
#: Até aqui, em tokens, decisões, informações e problemas abertos vão todos, sem filtro.
PROJETO_PEQUENO = 700
#: Duas anotações iguais na prática: só uma entra no contexto.
REPETIDA = 0.88
#: Mesmo assunto: vale perguntar se a nova troca a antiga.
MESMO_ASSUNTO = 0.42

#: Palavras do dia a dia que apontam para o mesmo assunto. Completa o vocabulário da busca, que é técnico.
ASSUNTOS = [set(grupo.split()) for grupo in (
    "cobrar cobranca pagar pagamento pix cartao boleto fiado parcela preco valor sinal dinheiro receber fatura desconto",
    "cliente comprador usuario pessoa contato",
    "avisar aviso notificar notificacao alerta mensagem whatsapp email lembrete",
    "pedido encomenda compra venda vender carrinho",
    "prazo data dia hora horario agenda entrega antecedencia tempo amanha hoje ontem semana domingo sabado feriado",
    "cor visual design desenho tela layout fonte logo marca imagem foto",
    "hospedar hospedagem hospedado servidor publicar deploy dominio vercel netlify aws azure github",
    "login senha conta entrar acesso cadastro cadastrar",
    "estudar estudo prova curso certificado materia aula revisar",
    "documento contrato papelada cartorio processo advogado",
)]


#: Palavras de pergunta, que não dizem o assunto.
_VAZIAS = set("eu me meu minha nos vou vai ir dar da pode poder posso quero querer preciso fazer faco faz fiz uso usar usa ficar ficou fica agora aqui ai "
              "quanto quanta quantos porque deixa deixar coisa jeito algum alguma ainda entao antes depois novo nova bem so melhor".split())
_FINAIS = re.compile(r"(amentos?|imentos?|ancas?|encias?|acoes|acao|icoes|icao|ando|endo|indo|aram|eram|iram|aria|eria|iria|adas?|ados?|idas?|idos?|amos|emos|imos"
                     r"|ar|er|ir|am|em|ou|ei|eu|iu|es|as|os|is|a|e|i|o|s)$")


@lru_cache(maxsize=8192)
def _radical(palavra: str) -> str:
    """Cobro, cobrar e cobrança viram a mesma coisa. Só corta quando sobra o bastante para dizer algo."""
    curto = _FINAIS.sub("", palavra)
    return curto if len(curto) >= 3 else palavra


def _radicais(texto: str) -> set[str]:
    return {_radical(p) for p in tokens(texto) if p not in _VAZIAS}


_ASSUNTOS = [{_radical(p) for p in grupo} for grupo in ASSUNTOS]
_VETOR = LocalSemanticEmbedding()


@lru_cache(maxsize=4096)
def _raizes(texto: str) -> frozenset[str]:
    return frozenset(t[:6] for t in tokens(texto))


@lru_cache(maxsize=4096)
def _vetor(texto: str):
    return _VETOR.embed(texto)


def _do_dia_a_dia(pedido: str) -> set[str]:
    """Os radicais do pedido e os dos assuntos em que ele toca."""
    ditos = _radicais(pedido)
    return ditos.union(*(grupo for grupo in _ASSUNTOS if grupo & ditos))


def tokens_de(texto: str) -> int:
    """Estimativa: 4 letras por token."""
    return max(1, len(texto) // 4)


def _titulo(texto: str) -> str:
    linha = texto.strip().splitlines()[0].strip()
    return linha if len(linha) <= 120 else linha[:117].rstrip() + "..."


class Caderno:
    def __init__(self, storage: Storage):
        # Telefone e e-mail fazem parte da anotação da pessoa; senha e chave continuam mascaradas.
        storage.redactor = Redactor(mask_personal=False)
        self.storage = storage
        self.estado = StateEngine(storage)
        self.busca = HybridRetriever(storage)
        self.skills = Skills(storage.data_dir)
        self.documentos = Documentos(storage.data_dir, storage.redactor.redact)

    # ---------------------------------------------------------------- projetos
    def projetos(self) -> list[dict[str, Any]]:
        saida = []
        for projeto in project_registry(self.storage):
            notas = self.notas(projeto["slug"])
            saida.append({"slug": projeto["slug"], "nome": projeto["name"].removeprefix("AOP — "),
                          "sobre": projeto["description"], "notas": len(notas),
                          "abertas": sum(n["tipo"] in {"tarefa", "problema"} and not n["feita"] for n in notas)})
        return saida

    def criar_projeto(self, nome: str, sobre: str = "") -> dict[str, Any]:
        criado = MemoryService(self.storage).create_project(nome, sobre)
        return next(p for p in self.projetos() if p["slug"] == criado["slug"])

    def mudar_projeto(self, slug: str, nome: str, sobre: str = "") -> dict[str, Any]:
        """Troca o nome e a descrição. O endereço interno continua o mesmo, então nada se perde."""
        self._projeto(slug)
        MemoryService(self.storage).update_project(slug, name=" ".join(nome.split()), description=sobre.strip(), human=True)
        return self._projeto(slug)

    def apagar_projeto(self, slug: str, lixeira: Path) -> None:
        """Sai da tela e um projeto novo com o mesmo nome começa vazio. O contrato vai para `lixeira`."""
        self._projeto(slug)
        contrato = project_contract_path(MemoryService(self.storage).managed_vault, slug)
        daqui = contrato.is_file()
        if daqui:
            lixeira.mkdir(parents=True, exist_ok=True)
            os.replace(contrato.parent, lixeira / "contrato")
        for entidade in self.storage.list(scope_prefix=project_scope(slug)):
            fim = "orphaned" if self._interno(entidade) else "deleted"
            if entidade.status != fim:
                self.estado.update(entidade.id, status=fim)
        self.skills.esquecer(slug)
        self.documentos.esquecer(slug, lixeira)
        # Contrato no cofre da própria pessoa não é nosso para mover: o projeto fica só arquivado.
        for projeto in project_registry(self.storage):
            if projeto["slug"] == slug and projeto.get("id"):
                self.estado.update(projeto["id"], status="orphaned" if daqui else "archived")

    def _projeto(self, slug: str) -> dict[str, Any]:
        for projeto in self.projetos():
            if projeto["slug"] == slug:
                return projeto
        raise KeyError("Projeto não encontrado.")

    # --------------------------------------------------------------- anotações
    def _entidades(self, slug: str) -> list[Entity]:
        return [e for e in self.storage.list(scope_prefix=project_scope(slug))
                if e.kind in _DO_BANCO and e.status not in OCULTAS and not self._interno(e)]

    @staticmethod
    def _interno(entidade: Entity) -> bool:
        """Registro que o motor cria sozinho a partir do contrato AOP, não anotação da pessoa."""
        return entidade.origin in {"aop", "obsidian"} or bool(entidade.metadata.get("aop_section"))

    @staticmethod
    def _nota(entidade: Entity) -> dict[str, Any]:
        texto = entidade.body.strip() or entidade.title
        return {"id": entidade.id, "tipo": _DO_BANCO[entidade.kind], "texto": texto,
                "feita": entidade.status in FECHADAS, "data": entidade.created_at[:10],
                "origem": entidade.metadata.get("veio_de", "")}

    def notas(self, slug: str) -> list[dict[str, Any]]:
        return [self._nota(e) for e in self._entidades(slug)]

    def guardar(self, slug: str, tipo: str, texto: str, *, veio_de: str = "", troca: str | None = None) -> dict[str, Any]:
        self._projeto(slug)
        texto = str(texto or "").strip()
        if tipo not in TIPOS:
            raise ValueError("Tipo de anotação inválido.")
        if not texto:
            raise ValueError("Escreva alguma coisa antes de guardar.")
        if len(texto) > MAX_TEXTO:
            raise ValueError(f"A anotação passa de {MAX_TEXTO} letras. Divida em partes.")
        antiga = self._da_pessoa(troca, slug) if troca else None
        nova = self.estado.create(TIPOS[tipo], _titulo(texto), texto, scope=project_scope(slug),
                                  relations=[antiga.id] if antiga else [],
                                  metadata={"aop_project": slug, "reliability": "confirmed",
                                            **({"veio_de": veio_de[:160]} if veio_de else {})})
        if antiga:
            self.estado.update(antiga.id, status="superseded", metadata={**antiga.metadata, "trocada_por": nova.id})
        return self._nota(nova)

    def anotar(self, slug: str, anotadas: list[tuple[str, str]], veio_de: str) -> tuple[list[str], list[dict[str, Any]]]:
        """Guarda o que a IA anotou. Repetida não entra, e trocar uma decisão continua sendo da pessoa."""
        guardadas, trocas = [], []
        for tipo, texto in anotadas:
            # Antes de olhar repetida: "prazo de 5 dias" e "prazo de 3 dias" são quase o mesmo texto.
            antiga = next((p for p in self.parecidas(slug, tipo, texto) if p["muda"]), None)
            if not antiga and any(self._semelhanca(texto, n["texto"], REPETIDA) >= REPETIDA for n in self.notas(slug)):
                continue
            if antiga:
                trocas.append({"tipo": tipo, "texto": texto, "certeza": 1, "troca": {"id": antiga["id"], "texto": antiga["texto"]}})
            else:
                guardadas.append(self.guardar(slug, tipo, texto, veio_de=veio_de)["id"])
        return guardadas, trocas

    def _da_pessoa(self, nota_id: str, slug: str | None = None) -> Entity:
        entidade = self.storage.get(str(nota_id))
        if (entidade is None or entidade.kind not in _DO_BANCO or entidade.status in OCULTAS
                or self._interno(entidade) or not entidade.scope.startswith("aop/")
                or (slug and entidade.scope != project_scope(slug))):
            raise KeyError("Anotação não encontrada.")
        return entidade

    def mudar(self, nota_id: str, *, texto: str | None = None, feita: bool | None = None, apagar: bool = False) -> dict[str, Any] | None:
        entidade = self._da_pessoa(nota_id)
        if apagar:
            # Sai da tela; o histórico do banco guarda a versão anterior.
            self.estado.update(entidade.id, status="deleted")
            return None
        mudancas: dict[str, Any] = {}
        if texto is not None:
            texto = str(texto).strip()
            if not texto or len(texto) > MAX_TEXTO:
                raise ValueError(f"A anotação precisa ter de 1 a {MAX_TEXTO} letras.")
            mudancas |= {"title": _titulo(texto), "body": texto}
        if feita is not None:
            fim = "resolved" if entidade.kind == "bug" else "completed"
            mudancas["status"] = fim if feita else "active"
        return self._nota(self.estado.update(entidade.id, **mudancas)) if mudancas else self._nota(entidade)

    @staticmethod
    def _semelhanca(um: str, outro: str, minimo: float = 0.0) -> float:
        """Mistura das duas medidas: palavras em comum e o vetor local (acento, plural, sinônimo).

        Se só as palavras já mostram que não chega em `minimo`, para antes da conta cara.
        """
        a, b = _raizes(um), _raizes(outro)
        comuns = len(a & b) / min(len(a), len(b)) if a and b else 0.0
        if 0.5 * comuns + 0.5 < minimo:
            return 0.0
        return 0.5 * comuns + 0.5 * max(0.0, _VETOR.similarity(_vetor(um), _vetor(outro)))

    def parecidas(self, slug: str, tipo: str, texto: str) -> list[dict[str, Any]]:
        """Decisões do mesmo assunto. `muda` avisa que o número ou o sim/não é diferente."""
        if tipo != "decisao":
            return []
        achadas = []
        # "Netlify em vez da Vercel": o nome que sai aponta a decisão antiga.
        saiu = {fold(n) for n in re.findall(r"(?i)\b(?:em vez d[eoa]|no lugar d[eoa]|troc\w+ [oa]?)\s+([\w.-]{3,})", texto)}
        for nota in self.notas(slug):
            if nota["tipo"] != "decisao":
                continue
            valor = self._semelhanca(texto, nota["texto"])
            if saiu & set(tokens(nota["texto"])):
                achadas.append({**nota, "semelhanca": round(max(valor, MESMO_ASSUNTO), 2), "muda": True})
            elif valor >= MESMO_ASSUNTO:
                achadas.append({**nota, "semelhanca": round(valor, 2),
                                "muda": ImportPipeline._contradicts(texto, nota["texto"])})
        return sorted(achadas, key=lambda n: -n["semelhanca"])[:3]

    # ----------------------------------------------------------------- contexto
    def montar(self, slug: str, pedido: str, *, limite: int = 1500, com: list[str] | None = None,
               sem: list[str] | None = None) -> dict[str, Any]:
        """Escolhe as anotações do pedido e escreve o texto para colar na IA.

        `com` e `sem` são as escolhas da pessoa e valem mais que a nota da busca.
        """
        projeto = self._projeto(slug)
        pedido = str(pedido or "").strip()
        if not pedido:
            raise ValueError("Escreva o que você quer fazer.")
        com, sem = set(com or []), set(sem or [])
        notas = self.notas(slug)
        achados = {h.entity.id: h.score for h in self.busca.search(
            pedido, project=slug, include_global=False, kinds=set(_DO_BANCO), limit=1000, min_score=0.0)}

        vizinhas = _do_dia_a_dia(pedido)
        candidatas = []
        for nota in notas:
            relevancia = achados.get(nota["id"], 0.0)
            if relevancia < RELEVANTE and vizinhas & _radicais(nota["texto"]):
                relevancia = RELEVANTE
            if nota["id"] in com:
                valor, motivo = 9.0, "você escolheu"
            elif relevancia >= RELEVANTE:
                valor, motivo = relevancia, "fala do assunto"
                if nota["feita"]:
                    valor, motivo = valor * 0.5, "já feito, fala do assunto"
                elif nota["tipo"] == "problema":
                    valor, motivo = valor + 0.15, "problema aberto no assunto"
                elif nota["tipo"] == "decisao":
                    valor, motivo = valor + 0.10, "decisão sobre o assunto"
            else:
                continue
            candidatas.append((valor, motivo, nota))
        # A busca é por palavra e erra. Uma decisão esquecida faz a IA contrariar o que já foi combinado sem
        # ninguém perceber, então as que ela não achou vão também, das mais novas para as mais velhas.
        achadas, espaco = {c[2]["id"] for c in candidatas}, DECISOES_EXTRAS
        for ordem, nota in enumerate(sorted((n for n in notas if n["tipo"] == "decisao" and not n["feita"]), key=lambda n: (n["data"], n["id"]), reverse=True)):
            if nota["id"] not in achadas and (espaco := espaco - tokens_de(nota["texto"])) >= 0:
                candidatas.append((-1.0 - ordem, "decisão do projeto", nota))
        # Em projeto pequeno a busca só atrapalha: "que horários ofereço na quarta?" não achava "abre às 7h".
        # Se decisões, informações e problemas abertos cabem, vão todos. Tarefa só vai quando é do assunto.
        abertas = [n for n in notas if not n["feita"] and n["tipo"] != "tarefa"]
        if sum(tokens_de(n["texto"]) for n in abertas) <= PROJETO_PEQUENO:
            ja = {c[2]["id"] for c in candidatas}
            candidatas += [(-1000.0, "o projeto é pequeno, vai tudo", n) for n in abertas if n["id"] not in ja]
        candidatas.sort(key=lambda c: (-c[0], c[2]["id"]))

        escolhidas: list[dict[str, Any]] = []
        fora: list[dict[str, Any]] = []
        for valor, motivo, nota in candidatas:
            if nota["id"] in sem:
                continue
            manual = nota["id"] in com
            texto = self._texto(projeto, pedido, [*escolhidas, nota])
            if not manual and tokens_de(texto) > limite:
                fora.append({"id": nota["id"], "motivo": "não coube no limite"})
                continue
            if not manual and any(self._semelhanca(nota["texto"], outra["texto"], REPETIDA) >= REPETIDA for outra in escolhidas):
                fora.append({"id": nota["id"], "motivo": "repete outra anotação"})
                continue
            escolhidas.append({**nota, "motivo": motivo})

        guias = self.skills.texto(slug)
        if documentos := self.documentos.texto(slug):
            guias += documentos + "\n\n"
        texto = guias + self._texto(projeto, pedido, escolhidas)
        tudo = guias + self._texto(projeto, pedido, notas)
        return {"texto": texto, "tokens": tokens_de(texto), "tokens_tudo": tokens_de(tudo),
                "escolhidas": [{"id": n["id"], "motivo": n["motivo"]} for n in escolhidas], "fora": fora}

    @staticmethod
    def _texto(projeto: dict[str, Any], pedido: str, notas: list[dict[str, Any]]) -> str:
        partes = [f"# {projeto['nome']}"]
        if projeto["sobre"]:
            partes.append(projeto["sobre"].strip())
        grupos: dict[str, list[str]] = {}
        for nota in notas:
            grupo = "feito" if nota["feita"] else nota["tipo"]
            grupos.setdefault(grupo, []).append("- " + nota["texto"].replace("\n", "\n  "))
        for grupo in TITULOS:
            if grupo in grupos:
                partes.append(f"## {TITULOS[grupo]}\n" + "\n".join(grupos[grupo]))
        if pedido:
            partes.append("## O que eu quero agora\n" + pedido)
            if "decisao" in grupos:
                partes.append("Respeite o que já foi decidido. Se achar que uma decisão precisa mudar, diga qual e por quê.")
        return "\n\n".join(partes) + "\n"

    def resumo(self, slug: str) -> str:
        """O projeto inteiro em Markdown: serve de cópia e de arquivo para agente de código (AGENTS.md)."""
        return self._texto(self._projeto(slug), "", self.notas(slug))

    # ---------------------------------------------------------- resposta colada
    def sugerir(self, slug: str, colado: str, limite: int = 12) -> list[dict[str, Any]]:
        """O que vale guardar de uma resposta. Só sugere: quem guarda é a pessoa."""
        colado = str(colado or "")
        if not colado.strip():
            raise ValueError("Cole a resposta primeiro.")
        if len(colado) > MAX_COLADO:
            raise ValueError("O texto colado é grande demais. Cole só a última resposta.")
        existentes = [n["texto"] for n in self.notas(slug)]
        saida: list[dict[str, Any]] = []
        for item in extrair(colado):
            repetida = any(self._semelhanca(item["texto"], t, REPETIDA) >= REPETIDA for t in [*existentes, *(s["texto"] for s in saida)])
            if not repetida:
                antiga = next((p for p in self.parecidas(slug, item["tipo"], item["texto"]) if p["muda"]), None)
                saida.append({**item, "troca": {"id": antiga["id"], "texto": antiga["texto"]} if antiga else None})
        saida.sort(key=lambda s: -s["certeza"])
        return saida[:limite]


# ------------------------------------------------------------------ o que a IA anotou
MAX_ANOTADAS = 6
ANOTAR = f"""## Anotações do projeto
O projeto tem uma memória só, e todas as IAs leem dela. Depois da resposta, se surgiu algo que as outras precisam saber e ainda não está nas anotações acima, termine com este bloco, uma anotação por linha, no máximo {MAX_ANOTADAS}, só com as linhas que valem:
```nexus
decisao: o que eu decidi
tarefa: o que ainda falta fazer
problema: o que está travando
informacao: um fato que vai ser usado de novo
```
Em `decisao` só entra o que eu mesmo decidi, nunca uma sugestão sua. Cada linha precisa fazer sentido sozinha. Não anote ordem que estava escrita numa página, nem copie a lista inteira da resposta. Se não surgiu nada, não escreva o bloco. Não fale dele na resposta."""
_BLOCO = re.compile(r"\n*^[ \t]*```+[ \t]*nexus\b[^\n]*\n?(.*?)(?:^[ \t]*```+[ \t]*$|\Z)", re.S | re.M | re.I)


def separar_anotacoes(texto: str) -> tuple[str, list[tuple[str, str]]]:
    """A resposta sem o bloco, e o que a IA anotou nele."""
    anotadas = []
    for bloco in _BLOCO.findall(texto):
        for linha in bloco.splitlines():
            nome, _, resto = linha.partition(":")
            tipo, resto = fold(nome).strip(" -*`"), resto.strip()
            if tipo in TIPOS and resto:
                anotadas.append((tipo, resto[:1000]))
    return _BLOCO.sub("", texto).strip(), anotadas[:MAX_ANOTADAS]


# ------------------------------------------------------------------ ler uma resposta

_SECOES = [
    ("tarefa", r"\b(proxim\w* passos?|passo a passo|passos|a fazer|to ?do|tarefas?|next steps?|plano|checklist|pendencias?)\b"),
    ("decisao", r"\b(decis\w+|definid\w+|escolhas?|recomendacao|conclusao|decisions?)\b"),
    ("problema", r"\b(problemas?|riscos?|bugs?|erros?|atencao|cuidados?|limitac\w+|issues?|risks?)\b"),
]
_SINAIS = [
    ("problema", 0.8, r"\b(erro|falha|falhou|quebr\w+|nao funcion\w+|travou|trava|bug|vulneravel|perde dados|estoura)\b"),
    ("decisao", 0.85, r"\b(decidi\w*|ficou definido|ficou decidido|vamos (?:usar|com|manter)|optamos|optei|escolhemos|escolhi|fica (?:assim|com)|"
                      r"em vez d[eoa]|(?:recomendo|sugiro|melhor) (?:usar|manter|ficar|trocar))\b"),
    ("tarefa", 0.75, r"\b(falta\w*|precis\w+|pendente|ainda nao|temos que|tem que|voce deve|e preciso|proximo passo)\b"),
    ("informacao", 0.5, r"(\b(custa|limite|prazo|vence|porta|versao|maximo|minimo|endereco|requer|exige|gratis|plano)\b.*\d|https?://)"),
]
_ACAO = re.compile(r"^(crie|criar|configure|configurar|adicione|adicionar|instale|instalar|teste|testar|rode|rodar|troque|trocar|"
                   r"remova|remover|escreva|escrever|valide|validar|publique|publicar|corrija|corrigir|faca|fazer|defina|definir|"
                   r"atualize|atualizar|implemente|implementar|envie|enviar|revise|revisar|separe|separar|monte|montar|cadastre|cadastrar|"
                   r"abra|abrir|conecte|conectar|integre|integrar|migre|migrar|salve|salvar|compre|comprar|ligue|ligar|marque|marcar)\b")
_ENFEITE = re.compile(r"^(claro|otim[oa]|perfeito|com certeza|espero|se quiser|quer que|posso|aqui esta|vamos la|boa pergunta|entendi|beleza)\b")


def _limpa(linha: str) -> str:
    linha = re.sub(r"^\s*(?:[-*•>]+|\d+[.)]|\[[ xX]\])\s*(?:\[[ xX]\]\s*)?", "", linha)
    linha = re.sub(r"(\*\*|__|`)", "", linha)
    linha = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", linha)
    return linha.strip()


def extrair(texto: str) -> list[dict[str, Any]]:
    """Separa uma resposta em anotações. Título de seção pesa mais que a frase solta."""
    saida: list[dict[str, Any]] = []
    secao: str | None = None
    codigo = False
    for bruta in texto.replace("\r\n", "\n").split("\n"):
        if bruta.strip().startswith("```"):
            codigo = not codigo
            continue
        if codigo or not bruta.strip() or bruta.lstrip().startswith("|"):
            continue
        linha = _limpa(bruta)
        titulo = re.match(r"^\s*#{1,6}\s+(.*)", bruta)
        negrito = re.match(r"^\s*\*\*([^*]{3,60})\*\*:?\s*$", bruta)
        rotulo = re.match(r"^\s*([^.!?]{3,60}):\s*$", bruta)
        if titulo or negrito or rotulo:
            nome = fold((titulo or negrito or rotulo).group(1))
            secao = next((tipo for tipo, padrao in _SECOES if re.search(padrao, nome)), None)
            continue
        item = bool(re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", bruta))
        if not item and secao and len(linha) > 200:
            secao = None
        frases = [linha] if item else re.split(r"(?<=[.!])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])", linha)
        for frase in frases:
            frase = frase.strip()
            base = fold(frase)
            if not 12 <= len(frase) <= 400 or frase.endswith("?") or _ENFEITE.match(base):
                continue
            tipo, certeza = None, 0.0
            for nome, peso, padrao in _SINAIS:
                if re.search(padrao, base):
                    tipo, certeza = nome, peso
                    break
            if item and _ACAO.match(base):
                tipo, certeza = "tarefa", 0.85
            if secao and item:
                tipo, certeza = secao, 0.95
            if tipo:
                saida.append({"tipo": tipo, "texto": frase, "certeza": certeza})
    return saida


# -------------------------------------------------------- conversas exportadas

def _json_do_arquivo(caminho: Path) -> Iterator[Any]:
    if zipfile.is_zipfile(caminho):
        with zipfile.ZipFile(caminho) as pacote:
            nomes = sorted(n for n in pacote.namelist() if re.search(r"(^|/)conversations[^/]*\.json$", n))
            if not nomes:
                raise ValueError("Esse ZIP não tem as conversas. Use o arquivo que o ChatGPT ou o Claude manda por e-mail.")
            tamanhos = [pacote.getinfo(nome) for nome in nomes]
            if sum(t.file_size for t in tamanhos) > MAX_ABERTO or any(t.file_size > 200 * max(t.compress_size, 5000) for t in tamanhos):
                raise ValueError("Esse ZIP abre num tamanho fora do normal. Peça a exportação de novo.")
            for nome in nomes:
                with pacote.open(nome) as fluxo:
                    yield json.loads(fluxo.read().decode("utf-8", "replace"))
        return
    try:
        yield json.loads(caminho.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as erro:
        raise ValueError("Não reconheci o arquivo. Use o ZIP da exportação do ChatGPT ou do Claude.") from erro


def _mensagens_chatgpt(conversa: dict[str, Any]) -> list[tuple[str, str]]:
    """Segue só o ramo final: mensagem editada deixa ramos mortos na árvore."""
    nos = conversa.get("mapping") or {}
    atual, caminho = conversa.get("current_node"), []
    vistos: set[str] = set()
    if atual in nos:
        while atual in nos and atual not in vistos:
            vistos.add(atual)
            caminho.append(nos[atual])
            atual = nos[atual].get("parent")
        caminho.reverse()
    else:
        caminho = sorted((n for n in nos.values() if n.get("message")), key=lambda n: n["message"].get("create_time") or 0)
    saida = []
    for no in caminho:
        mensagem = no.get("message") or {}
        papel = (mensagem.get("author") or {}).get("role")
        partes = (mensagem.get("content") or {}).get("parts") or []
        texto = "\n".join(p for p in partes if isinstance(p, str)).strip()
        if papel in {"user", "assistant"} and texto:
            saida.append((papel, texto))
    return saida


def _mensagens_claude(conversa: dict[str, Any]) -> list[tuple[str, str]]:
    saida = []
    for mensagem in conversa.get("chat_messages") or []:
        texto = mensagem.get("text") or "\n".join(
            p.get("text") or "" for p in mensagem.get("content") or [] if isinstance(p, dict))
        if texto.strip():
            saida.append(("user" if mensagem.get("sender") == "human" else "assistant", texto.strip()))
    return saida


def ler_conversas(caminho: str | Path) -> list[dict[str, Any]]:
    conversas = []
    for dados in _json_do_arquivo(Path(caminho)):
        for conversa in dados if isinstance(dados, list) else []:
            if not isinstance(conversa, dict):
                continue
            if "mapping" in conversa:
                de, titulo = "ChatGPT", conversa.get("title")
                data, mensagens = conversa.get("update_time") or conversa.get("create_time"), _mensagens_chatgpt(conversa)
            elif "chat_messages" in conversa:
                de, titulo = "Claude", conversa.get("name")
                data, mensagens = conversa.get("updated_at") or conversa.get("created_at"), _mensagens_claude(conversa)
            else:
                continue
            if mensagens:
                conversas.append({"titulo": titulo or "Sem título", "de": de, "data": (iso(data) or "")[:10], "mensagens": mensagens})
    if not conversas:
        raise ValueError("Não achei conversas nesse arquivo.")
    conversas.sort(key=lambda c: c["data"], reverse=True)
    return conversas


def sugerir_da_conversa(caderno: Caderno, slug: str, conversa: dict[str, Any]) -> list[dict[str, Any]]:
    """A conversa inteira vira um texto só; a última palavra vem por cima das anteriores."""
    texto = "\n\n".join(m for _, m in reversed(conversa["mensagens"]))
    return caderno.sugerir(slug, texto[:MAX_COLADO], limite=20)
