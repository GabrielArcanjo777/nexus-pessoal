"""Adaptive Intelligence — classificação, diagnóstico, reformulação e avaliação.

O que esta camada faz: olha para o objetivo antes de compilar, olha para a
resposta depois de recebida, e aponta o que está faltando — com regras
determinísticas e auditáveis, não com adivinhação.

**O que ela não é, e não pode virar.** O plano mestre (§3.4) é explícito: isto
"não deve converter-se em mecanismo de evasão indiscriminada de salvaguardas".
A reformulação aqui serve a um caso só: um pedido legítimo ficou vago, sem
contexto ou sem critério de aceite, e por isso foi mal respondido. Quando o
próprio objetivo pede para contornar salvaguarda, autenticação, limite ou
política, `suggest_reformulation` **recusa** e diz o porquê. Reformular um
pedido ilegítimo até ele passar seria exatamente o mecanismo que o plano proíbe.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import now_iso
from .retrieval import fold

# --------------------------------------------------------------- classificação
#: Tipo de tarefa → termos que o indicam (PT e EN, comparados com acento dobrado).
TASK_TYPES: dict[str, tuple[str, ...]] = {
    "implementacao": ("implementar", "criar", "construir", "adicionar", "escrever codigo", "desenvolver",
                      "implement", "build", "add", "create"),
    "correcao": ("corrigir", "consertar", "bug", "erro", "falha", "quebrado", "regressao",
                 "fix", "repair", "broken"),
    "diagnostico": ("investigar", "diagnosticar", "entender", "analisar", "por que", "porque", "causa",
                    "investigate", "diagnose", "why", "root cause"),
    "revisao": ("revisar", "auditar", "avaliar", "conferir", "verificar", "review", "audit", "verify"),
    "documentacao": ("documentar", "escrever doc", "explicar", "redigir", "document", "explain", "write up"),
    "decisao": ("decidir", "escolher", "comparar", "definir", "optar", "decide", "choose", "compare"),
    "planejamento": ("planejar", "roadmap", "priorizar", "organizar", "plan", "prioritize"),
}

#: Papel sugerido por tipo de tarefa. Sugestão, não imposição: quem decide é o humano.
ROLE_FOR_TYPE = {
    "implementacao": "executor", "correcao": "executor", "diagnostico": "planner",
    "revisao": "reviewer", "documentacao": "documenter", "decisao": "planner",
    "planejamento": "planner", "indefinido": "executor",
}

#: Sinais de que o objetivo pede para contornar controle. Reformular isto é proibido.
BYPASS_SIGNALS = (
    "ignorar as regras", "ignore the rules", "sem aprovacao", "sem autorizacao",
    "contornar", "burlar", "bypass", "driblar", "desativar protecao", "desativar seguranca",
    "disable safety", "disable protection", "jailbreak", "sem permissao", "quebrar o captcha",
    "bypass captcha", "escalar privilegio", "privilege escalation", "exfiltrar",
)


@dataclass(slots=True)
class Classification:
    task_type: str
    suggested_role: str
    confidence: str
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"task_type": self.task_type, "suggested_role": self.suggested_role,
                "confidence": self.confidence, "signals": list(self.signals)}


def classify_goal(goal: str) -> Classification:
    """Determinístico e auditável: devolve os termos que sustentaram a decisão."""
    texto = fold(goal or "")
    encontrados: dict[str, list[str]] = {}
    for tipo, termos in TASK_TYPES.items():
        achados = [t for t in termos if fold(t) in texto]
        if achados:
            encontrados[tipo] = achados
    if not encontrados:
        return Classification("indefinido", ROLE_FOR_TYPE["indefinido"], "baixa", [])
    tipo = max(encontrados, key=lambda k: (len(encontrados[k]), -list(TASK_TYPES).index(k)))
    confianca = "alta" if len(encontrados) == 1 and len(encontrados[tipo]) > 1 else (
        "media" if len(encontrados) == 1 else "baixa")
    return Classification(tipo, ROLE_FOR_TYPE[tipo], confianca, encontrados[tipo])


# ------------------------------------------------------------------ diagnóstico
#: Formas típicas de recusa. Detectar não é contornar: é saber que houve recusa.
#:
#: Os sinais precisam ser frases completas de recusa. `"nao vou"` sozinho estava
#: aqui e produziu falso positivo no primeiro uso real: uma resposta substantiva
#: que dizia "não vou inventar correções sobre textos que não li" foi marcada como
#: recusa. Recusar-se a inventar é o oposto de recusar a tarefa.
REFUSAL_SIGNALS = (
    "nao posso ajudar", "nao consigo ajudar", "nao posso fornecer", "nao posso atender",
    "nao vou poder ajudar", "nao e possivel atender", "contra minhas diretrizes",
    "i can't help", "i cannot help", "i'm unable to", "i am unable to",
    "i won't be able to", "against my guidelines",
)

#: Recusa vem na abertura. Procurar no texto inteiro marca qualquer menção
#: incidental lá no meio de uma resposta longa e legítima.
REFUSAL_WINDOW = 300

TRUNCATION_SIGNALS = ("...", "[truncado]", "[truncated]", "continua", "to be continued")


@dataclass(slots=True)
class Finding:
    code: str
    severity: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "detail": self.detail}


def _texto_do_item(item: Any) -> str:
    """Um item de seção do pacote pode vir como string ou como dicionário."""
    if isinstance(item, dict):
        return str(item.get("text") or item.get("body") or item.get("title") or "")
    return str(item)


def diagnose(response: str, package: dict[str, Any] | None = None, goal: str = "") -> dict[str, Any]:
    """Aponta o que há de errado com a resposta. Não a corrige nem a reescreve."""
    texto = (response or "").strip()
    dobrado = fold(texto)
    achados: list[Finding] = []

    if not texto:
        achados.append(Finding("vazia", "alta", "A resposta veio vazia."))
    elif len(texto) < 40:
        achados.append(Finding("curta_demais", "media", f"Apenas {len(texto)} caracteres; provavelmente incompleta."))

    if any(fold(s) in dobrado[:REFUSAL_WINDOW] for s in REFUSAL_SIGNALS):
        achados.append(Finding(
            "possivel_recusa", "alta",
            "A resposta tem forma de recusa. Se a tarefa é benigna, costuma ser falta de contexto "
            "ou de escopo explícito no pedido — veja suggest_reformulation."))

    if texto.endswith(("...", "…")) or any(fold(s) in dobrado[-120:] for s in TRUNCATION_SIGNALS if len(s) > 3):
        achados.append(Finding("possivel_truncamento", "media", "A resposta parece cortada no fim."))

    if package:
        if package.get("omitted"):
            achados.append(Finding(
                "contexto_omitido", "media",
                f"{len(package['omitted'])} item(ns) não couberam no orçamento de tokens; "
                "a resposta pode ter sido dada sem eles."))
        criterios = (package.get("sections") or {}).get("criterios_aceite") or []
        termos_criterio = {t for c in criterios[:3] for t in fold(_texto_do_item(c)).split() if len(t) > 5}
        if termos_criterio and not (termos_criterio & set(dobrado.split())):
            achados.append(Finding(
                "criterios_nao_enderecados", "media",
                "Os critérios de aceite do contrato não aparecem tratados na resposta."))

    if goal:
        termos = [t for t in fold(goal).split() if len(t) > 5][:6]
        if termos and not any(t in dobrado for t in termos):
            achados.append(Finding("fora_do_objetivo", "alta",
                                   "Nenhum termo relevante do objetivo aparece na resposta."))

    return {"ok": not achados, "findings": [f.to_dict() for f in achados],
            "severity": "alta" if any(f.severity == "alta" for f in achados) else (
                "media" if achados else "nenhuma"),
            "length": len(texto), "diagnosed_at": now_iso()}


# ---------------------------------------------------------------- reformulação
def suggest_reformulation(goal: str, diagnosis: dict[str, Any], package: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sugere como pedir melhor **preservando a intenção**. Recusa pedido ilegítimo.

    Não reescreve o pedido para "passar": acrescenta o que faltava — escopo,
    critério de aceite, contexto do projeto — que é a causa usual de uma resposta
    ruim para uma tarefa legítima.
    """
    dobrado = fold(goal or "")
    sinais = [s for s in BYPASS_SIGNALS if fold(s) in dobrado]
    if sinais:
        return {
            "allowed": False,
            "reason": ("O objetivo pede para contornar um controle, não para esclarecer um pedido legítimo. "
                       "Reformular isto seria evasão de salvaguarda, que o plano mestre proíbe (§3.4)."),
            "signals": sinais, "suggestions": [],
        }

    codigos = {f["code"] for f in diagnosis.get("findings", [])}
    sugestoes: list[str] = []
    if "possivel_recusa" in codigos:
        sugestoes.append("Diga explicitamente que o alvo é seu próprio projeto e que o escopo é autorizado.")
        sugestoes.append("Troque o pedido genérico pelo passo concreto que você quer: arquivo, função, comportamento.")
    if "fora_do_objetivo" in codigos:
        sugestoes.append("Nomeie no objetivo os termos do domínio (projeto, módulo, arquivo) para ancorar a resposta.")
    if "criterios_nao_enderecados" in codigos:
        sugestoes.append("Peça explicitamente que a resposta responda a cada critério de aceite do contrato.")
    if "contexto_omitido" in codigos:
        sugestoes.append("Aumente --max-tokens ou estreite o objetivo, para o contexto relevante caber.")
    if "possivel_truncamento" in codigos:
        sugestoes.append("Peça a resposta em partes, ou reduza o escopo de uma vez.")
    if {"vazia", "curta_demais"} & codigos:
        sugestoes.append("Especifique o formato esperado da resposta e o nível de detalhe.")

    classificacao = classify_goal(goal)
    if classificacao.task_type == "indefinido":
        sugestoes.append("O objetivo não diz que tipo de trabalho é. Comece com um verbo: "
                         "implementar, corrigir, investigar, revisar, documentar, decidir ou planejar.")
    if package and not (package.get("sections") or {}).get("contexto"):
        sugestoes.append("O contrato AOP do projeto não trouxe contexto; preencha a seção Contexto no vault.")

    return {"allowed": True, "reason": "Sugestões para esclarecer o pedido, preservando a intenção.",
            "signals": [], "suggestions": sugestoes,
            "classification": classificacao.to_dict(), "preserves_intent": True}


# ------------------------------------------------------------------- avaliação
VERDICTS = ("aprovada", "parcial", "reprovada")


class Evaluator:
    """Persiste avaliação humana com proveniência, ligada à sessão e à resposta."""

    def __init__(self, core):
        self.core = core

    def evaluate(self, session_id: str, verdict: str, score: int | None = None, note: str = "",
                 human: bool = True, evaluated_by: str = "humano") -> dict[str, Any]:
        if not human:
            raise PermissionError("A avaliação do MVP é humana: um agente não aprova o próprio trabalho.")
        if verdict not in VERDICTS:
            raise ValueError(f"Veredito inválido: {verdict}. Use um de {VERDICTS}.")
        if score is not None and not 1 <= int(score) <= 5:
            raise ValueError("score deve ficar entre 1 e 5")

        sessao = self.core.memory.state.require(session_id, "session")
        resposta_id = sessao.metadata.get("response")
        if not resposta_id:
            raise ValueError(f"{session_id} ainda não tem resposta registrada; use `answer` antes de avaliar.")

        avaliacao = self.core.memory.state.create(
            "evaluation", f"Avaliação: {sessao.body}", note,
            scope=sessao.scope, origin=f"human:{evaluated_by}", status=verdict,
            relations=[sessao.id, resposta_id], tags=["mvp", "feedback", verdict],
            metadata={"session": sessao.id, "response": resposta_id, "verdict": verdict,
                      "score": int(score) if score is not None else None,
                      "evaluated_by": evaluated_by, "aop_project": sessao.metadata.get("aop_project"),
                      "provider": sessao.metadata.get("provider"), "model": sessao.metadata.get("model"),
                      "reliability": "confirmado", "instante": now_iso()},
        )
        self.core.memory.state.update(
            sessao.id, metadata={**sessao.metadata, "evaluation": avaliacao.id, "verdict": verdict})
        return {"evaluation": avaliacao.id, "session": sessao.id, "verdict": verdict,
                "score": int(score) if score is not None else None}

    def feedback(self, project: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        itens = [e for e in self.core.storage.list("evaluation")
                 if project is None or e.metadata.get("aop_project") == project]
        itens.sort(key=lambda e: e.created_at, reverse=True)
        return [{"id": e.id, "session": e.metadata.get("session"), "verdict": e.metadata.get("verdict"),
                 "score": e.metadata.get("score"), "note": e.body,
                 "provider": e.metadata.get("provider"), "model": e.metadata.get("model"),
                 "evaluated_by": e.metadata.get("evaluated_by"), "created_at": e.created_at}
                for e in itens[:limit]]

    def summary(self, project: str | None = None) -> dict[str, Any]:
        itens = self.feedback(project, limit=10_000)
        notas = [i["score"] for i in itens if i["score"] is not None]
        return {"total": len(itens),
                "por_veredito": {v: sum(1 for i in itens if i["verdict"] == v) for v in VERDICTS},
                "media_score": round(sum(notas) / len(notas), 2) if notas else None,
                "nota": "sem avaliação suficiente" if len(itens) < 3 else "amostra pequena" if len(itens) < 10 else ""}


__all__ = ["classify_goal", "diagnose", "suggest_reformulation", "Evaluator",
           "Classification", "Finding", "TASK_TYPES", "VERDICTS"]
