"""Intent Intelligence — o que o pedido realmente pede (Excellence Engine §3.1).

`agent.adaptive.classify_goal` responde *que tipo de tarefa* é (implementação,
correção, revisão...). Este módulo é a camada acima: a partir do texto do
pedido, identifica o objetivo, os entregáveis, as restrições, a complexidade e
o que ainda precisa ser perguntado ao usuário.

Regras do módulo, e por que existem:

* **Nada é inventado.** Entregável só entra se um termo do texto o sustentar
  (a evidência acompanha cada item). Sem entregável no texto, a saída é uma
  pergunta, não um palpite.
* **Dito e inferido nunca se misturam.** Restrição explícita é trecho literal do
  pedido (`origin="explicita"`). Restrição implícita é conclusão de uma regra
  nomeada (`origin="inferida"`, com `rule` e `trigger`). O que veio do contexto
  fornecido pelo chamador fica `origin="contexto"`.
* **Ambiguidade que muda o resultado vira pergunta.** Referente vago ("isso"),
  verbo de melhoria sem critério e alternativa aberta ("PDF ou planilha") geram
  pergunta — a menos que o contexto já responda; nesse caso a pergunta é
  suprimida e a supressão fica registrada em `answered_by_context`.
* **Crítico exige humano.** Complexidade `critica` liga
  `requires_human_validation` com os motivos.
* **Auditável.** Decisão por regra determinística: nenhuma chamada de rede,
  nenhum modelo, nenhuma execução de código, nenhuma dependência nova. A
  limitação é real: sinônimo fora dos catálogos abaixo não é reconhecido, e o
  resultado diz isso por meio de confiança baixa ou média, não fingindo certeza.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping

from .adaptive import classify_goal

RULES_VERSION = "intent-rules-1"


# ------------------------------------------------------------------ utilidades
def _fold_aligned(text: str) -> str:
    """Minúsculas sem acento, **com o mesmo comprimento** do original.

    `retrieval.fold` usa casefold (ß → ss) e pode mudar o comprimento; aqui os
    índices do texto dobrado precisam apontar para o mesmo trecho do original,
    para que a restrição explícita seja citada literalmente.
    """
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).lower()
        out.append(base if len(base) == 1 else ch.lower()[:1] or ch)
    return "".join(out)


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


# ---------------------------------------------------------------- vocabulário
#: Ação → padrão (texto dobrado). A primeira ação no texto define o objetivo.
ACTIONS: dict[str, str] = {
    "criar": r"\bcri(?:ar|e|a|em)\b|\bcreate\b",
    "implementar": r"\bimplement(?:ar|e|a|em)?\b",
    "escrever": r"\bescrev(?:er|a|e|am)\b|\bwrite\b",
    "gerar": r"\bger(?:ar|e|a|em)\b|\bgenerate\b",
    "corrigir": r"\bcorrig(?:ir|e|a)\b|\bcorrij(?:a|am)\b|\bconsert(?:ar|e|a)\b|\bfix\b",
    "investigar": r"\binvestig(?:ar|ue|a)\b|\bdiagnostic(?:ar|a|e)\b|\binvestigate\b",
    "revisar": r"\brevis(?:ar|e|a)\b|\baudit(?:ar|e|a)\b|\breview\b",
    "documentar": r"\bdocument(?:ar|e|a)\b",
    "analisar": r"\banalis(?:ar|e|a)\b",
    "migrar": r"\bmigr(?:ar|e|a)\b|\bmigrate\b",
    "refatorar": r"\brefator(?:ar|e|a)\b|\brefactor\b",
    "integrar": r"\bintegr(?:ar|e|a)\b",
    "apagar": r"\bapag(?:ar|ue|a)\b|\bexclu(?:ir|a|i)\b|\bdelet(?:ar|e|a)\b|\bremov(?:er|a|e)\b|\bdelete\b",
    "adicionar": r"\badicion(?:ar|e|a)\b|\badd\b",
    "atualizar": r"\batualiz(?:ar|e|a)\b|\bupdate\b",
    "planejar": r"\bplanej(?:ar|e|a)\b",
    "comparar": r"\bcompar(?:ar|e|a)\b|\bcompare\b",
    "explicar": r"\bexplic(?:ar|ue|a)\b|\bexplain\b",
    "resumir": r"\bresum(?:ir|a|e)\b|\bsummarize\b",
    "traduzir": r"\btraduz(?:ir|a)?\b|\btranslate\b",
    "configurar": r"\bconfigur(?:ar|e|a)\b",
    # verbos vagos: dizem que algo deve mudar, mas não para onde
    "melhorar": r"\bmelhor(?:ar|e|a|em)\b|\bimprove\b",
    "otimizar": r"\botimiz(?:ar|e|a)\b|\boptimize\b",
    "ajustar": r"\bajust(?:ar|e|a)\b",
    "arrumar": r"\barrum(?:ar|e|a)\b",
    "mexer": r"\bmex(?:er|a|e)\b",
    "resolver": r"\bresolv(?:er|a|e)\b",
    "ver": r"\bv(?:er|eja)\b|\bd(?:ar|a|e) uma olhada\b",
}
_ACTION_RX = {name: _rx(p) for name, p in ACTIONS.items()}

VAGUE_ACTIONS = frozenset({"melhorar", "otimizar", "ajustar", "arrumar", "mexer", "resolver", "ver"})

#: Entregável que o próprio verbo sustenta ("corrigir X" entrega uma correção).
DELIVERABLE_FROM_ACTION = {
    "corrigir": "correção", "investigar": "diagnóstico", "revisar": "parecer de revisão",
    "migrar": "migração", "apagar": "exclusão", "traduzir": "tradução", "resumir": "resumo", "comparar": "comparação",
    "explicar": "explicação",
}

#: Substantivo de entregável → nome canônico.
DELIVERABLES: tuple[tuple[str, str], ...] = (
    (r"\brelatorios?\b|\breport\b", "relatório"),
    (r"\bdocumentacao\b|\bdocumentos?\b|\breadme\b", "documento"),
    (r"\btest(?:e|es)\b|\btests?\b", "testes"),
    (r"\bscripts?\b", "script"),
    (r"\bfuncao\b|\bfuncoes\b|\bfunction\b", "função"),
    (r"\bmodulos?\b|\bmodule\b", "módulo"),
    (r"\bclasses?\b", "classe"),
    (r"\bendpoints?\b|\bapi\b", "API"),
    (r"\bplanilhas?\b|\bspreadsheet\b", "planilha"),
    (r"\bapresentac(?:ao|oes)\b|\bslides?\b|\bdeck\b", "apresentação"),
    (r"\bgraficos?\b|\bdashboard\b|\bpainel\b", "painel ou gráfico"),
    (r"\bresumo\b|\bsumario\b", "resumo"),
    (r"\bplano\b|\broadmap\b|\bcronograma\b", "plano"),
    (r"\be-?mails?\b|\bmensage(?:m|ns)\b", "mensagem"),
    (r"\bcommits?\b", "commit"),
    (r"\bpull request\b|\bpr\b", "pull request"),
    (r"\btabelas?\b", "tabela"),
    (r"\bdiagramas?\b", "diagrama"),
    (r"\badrs?\b", "ADR"),
    (r"\bpropostas?\b", "proposta"),
    (r"\bchecklist\b", "checklist"),
    (r"\bparecer\b", "parecer"),
    (r"\bpatch\b", "patch"),
    (r"\bprototipos?\b|\bmockups?\b", "protótipo"),
)
_DELIVERABLE_RX = tuple((_rx(p), name) for p, name in DELIVERABLES)

_FILE_RX = _rx(r"(?<![\w/\\.-])((?:[\w.-]+[/\\])*[\w-]+\.(?:py|md|json|tsx?|jsx?|csv|sql|ya?ml|toml|html|txt|ipynb|xlsx|docx|pptx))\b")
_CODE_FILE_RX = _rx(r"\.(?:py|tsx?|jsx?|sql)\b")

#: Palavra que, logo antes de um substantivo, indica que ele é alvo e não produto:
#: em "testes para a função", a função é testada, não entregue.
TARGET_PREPOSITIONS = frozenset("para pra de do da dos das em no na nos nas sobre ao aos contra sob".split())
ARTICLES = frozenset("o a os as um uma uns umas novo nova novos novas the".split())

VAGUE_REFERENTS = frozenset(
    "isso isto aquilo ai ali la aqui ele ela eles elas coisa coisas negocio tudo esse essa este esta "
    "aquele aquela sempre de do da it this that".split()) | ARTICLES

_CRITERION_RX = _rx(r"\d|%|\bpara (?:que|ficar)\b|\bmais (?:rapido|leve|claro|simples|curto|legivel|barato)\b"
                    r"|\bmenos\b|\bcriterio|\bmeta\b|\blatencia\b|\btempo de\b|\bque (?:fique|passe)\b")

# ---------------------------------------------------------------- restrições
#: Marcador → tipo. O trecho vai do marcador até o fim da oração.
_CLAUSE_MARKERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_rx(r"\b(?:nao|sem|nunca|jamais|nem)\b"), "proibicao"),
    (_rx(r"\b(?:apenas|somente|so|exclusivamente|unicamente)\b"), "escopo"),
    (_rx(r"\b(?:no maximo|no minimo|ate|prazo|limite|dentro de)\b"), "limite"),
    (_rx(r"\b(?:deve|devem|precisa|precisam|obrigatori\w*|tem que)\b"), "requisito"),
)
#: Formato e linguagem: o trecho é só a expressão, não a oração inteira.
_FORMAT_RX = _rx(r"\bem (?:python|javascript|typescript|java|go|rust|sql|markdown|json|csv|pdf|html|yaml"
                 r"|portugues|ingles|espanhol)\b|\bformato \w+")
_CLAUSE_END_RX = _rx(r"[,;\n]|\.(?=\s|$)")

#: Regras de inferência. Cada uma diz o que a disparou e por quê.
IMPLICIT_RULES: tuple[dict[str, Any], ...] = (
    {"id": "backup_antes_de_alterar_dados",
     "trigger": r"\b(?:banco|base) de dados\b|\bschema\b|\bmigr\w*|\bsqlite\b|\bvault\b|\bbanco\b",
     "text": "Fazer backup e ter plano de reversão antes de alterar dados.",
     "rule": "o pedido toca armazenamento de dados", "skip_if": r"backup"},
    {"id": "confirmar_exclusao",
     "trigger": ACTIONS["apagar"], "also": r"\b(?:registros?|dados?|banco|tabelas?|arquivos?|contas?|usuarios?|clientes?|vault)\b",
     "text": "Exclusão exige confirmação humana explícita antes de executar.",
     "rule": "o pedido apaga dados", "skip_if": r"confirm"},
    {"id": "dados_sensiveis",
     "trigger": r"dados pessoais|dados de clientes?|\bcpf\b|\bsenhas?\b|credencia\w*|\btokens?\b|segredos?|chaves? de api|api keys?",
     "text": "Não expor dados pessoais ou segredos em saída, log ou commit.",
     "rule": "o pedido envolve dado pessoal ou segredo", "skip_if": r"expor|mascar|anonim"},
    {"id": "validar_fora_de_producao",
     "trigger": r"\bproducao\b|\bdeploy\w*|\bproduction\b",
     "text": "Mudança em produção precisa ser validada fora dela e ser reversível.",
     "rule": "o pedido afeta produção", "skip_if": r"staging|homologa"},
    {"id": "preservar_comportamento",
     "trigger": r"\.(?:py|tsx?|jsx?|sql)\b|\bcodigo\b|\bfuncao\b|\bmodulo\b|\bclasse\b",
     "text": "Não quebrar testes nem comportamento existentes.",
     "rule": "o pedido mexe em código", "skip_if": r"quebrar|regress"},
    {"id": "revisar_antes_de_enviar",
     # "clientes" sozinho não basta: "dados de clientes" não é envio a terceiros
     "trigger": r"\bpublicar\b|\benviar\b|\bdiretoria\b|\bpara (?:o|os|a|as) clientes?\b|\bpublish\b",
     "text": "Conteúdo destinado a terceiros deve ser revisado antes do envio.",
     "rule": "o pedido tem destinatário externo", "skip_if": r"revis"},
)
_PT_WORDS_RX = _rx(r"\b(?:de|da|do|para|com|sem|que|nao|em|uma|um|os|as|isso|esse|essa)\b")
_EXPLICIT_LANGUAGE_RX = _rx(r"\bem (?:portugues|ingles|espanhol)\b")

# --------------------------------------------------------------- complexidade
#: Critérios de criticidade: (motivo, padrão, padrão adicional obrigatório ou None).
CRITICAL_RULES: tuple[tuple[str, str, str | None], ...] = (
    ("afeta ambiente de produção", r"\bproducao\b|\bdeploy\w*|\bproduction\b", None),
    ("apaga dados", ACTIONS["apagar"],
     r"\b(?:registros?|dados?|banco|tabelas?|arquivos?|contas?|usuarios?|clientes?|backups?|vault)\b"),
    ("migra dados", r"\bmigr\w*", r"\bbanco\b|\bdados\b|\bschema\b|\bvault\b|\bsqlite\b"),
    ("envolve dado pessoal ou segredo",
     r"dados pessoais|\bcpf\b|\bsenhas?\b|credencia\w*|\btokens?\b|segredos?|chaves? de api|api keys?", None),
    ("envolve dinheiro", r"\bpagamentos?\b|\btransferenc\w*|\bfinanceir\w*|\bcobranc\w*|\breembols\w*", None),
    ("declara efeito irreversível", r"\birreversive\w*|\bpermanente\w*", None),
    ("altera controle de segurança", r"\bseguranca\b|\bpermiss(?:ao|oes)\b|\bfirewall\b", None),
)
_COMPLEX_RX = _rx(r"\barquitetura\b|\bintegr\w*|\brefator\w*|\bpipeline\b|\bmigr\w*|\bmultiplos\b"
                  r"|\bvarios (?:modulos|sistemas|servicos)\b|\bend-to-end\b|\bponta a ponta\b")

_STOPWORDS = frozenset(
    "a o as os um uma de do da dos das em no na nos nas por para pra com sem que e ou se ao aos the of and or "
    "to in on for with is are this that it isso isto esse essa ai aqui la mais menos muito".split())


# ------------------------------------------------------------------- modelos
@dataclass(slots=True)
class Objective:
    status: str                 # definido | vago | indefinido
    action: str | None = None
    object: str | None = None
    text: str | None = None     # trecho literal do pedido
    origin: str = "texto"       # texto | contexto | nenhuma
    evidence: list[str] = field(default_factory=list)
    resolved_object: str | None = None  # referente fornecido pelo contexto

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "action": self.action, "object": self.object, "text": self.text,
                "origin": self.origin, "evidence": list(self.evidence), "resolved_object": self.resolved_object}


@dataclass(slots=True)
class Deliverable:
    name: str
    origin: str                 # texto | contexto
    evidence: str               # termo que o sustenta
    kind: str = "substantivo"   # substantivo | arquivo | derivado_do_verbo | contexto

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "origin": self.origin, "evidence": self.evidence, "kind": self.kind}


@dataclass(slots=True)
class Restriction:
    text: str
    origin: str                 # explicita | inferida | contexto
    kind: str
    rule: str | None = None     # só para inferida
    trigger: str | None = None  # termo do texto que disparou a regra

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "origin": self.origin, "kind": self.kind,
                "rule": self.rule, "trigger": self.trigger}


@dataclass(slots=True)
class Question:
    id: str
    question: str
    reason: str
    readings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "question": self.question, "reason": self.reason, "readings": list(self.readings)}


@dataclass(slots=True)
class IntentAnalysis:
    request: str
    status: str                 # definida | parcial | indefinida
    confidence: str             # alta | media | baixa
    objective: Objective
    deliverables: list[Deliverable]
    targets: list[str]
    explicit_restrictions: list[Restriction]
    implicit_restrictions: list[Restriction]
    context_restrictions: list[Restriction]
    complexity: str             # simples | complexa | critica
    complexity_reasons: list[str]
    requires_human_validation: bool
    human_validation_reasons: list[str]
    questions: list[Question]
    answered_by_context: list[dict[str, Any]]
    task: dict[str, Any]

    @property
    def needs_user_input(self) -> bool:
        return bool(self.questions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request": self.request, "status": self.status, "confidence": self.confidence,
            "objective": self.objective.to_dict(),
            "deliverables": [d.to_dict() for d in self.deliverables],
            "targets": list(self.targets),
            "restrictions": {
                "explicit": [r.to_dict() for r in self.explicit_restrictions],
                "implicit": [r.to_dict() for r in self.implicit_restrictions],
                "context": [r.to_dict() for r in self.context_restrictions],
            },
            "complexity": self.complexity, "complexity_reasons": list(self.complexity_reasons),
            "requires_human_validation": self.requires_human_validation,
            "human_validation_reasons": list(self.human_validation_reasons),
            "questions": [q.to_dict() for q in self.questions],
            "needs_user_input": self.needs_user_input,
            "answered_by_context": [dict(a) for a in self.answered_by_context],
            "task": dict(self.task),
            "method": "regras", "rules_version": RULES_VERSION,
        }


# ------------------------------------------------------------------- análise
def _clause_end(folded: str, start: int) -> int:
    m = _CLAUSE_END_RX.search(folded, start)
    return m.start() if m else len(folded)


def _restriction_spans(original: str, folded: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    markers = sorted(((m.start(), kind) for rx, kind in _CLAUSE_MARKERS for m in rx.finditer(folded)))
    pos = 0
    for start, kind in markers:
        if start < pos:
            continue  # já coberto por uma oração anterior
        end = _clause_end(folded, start)
        if original[start:end].strip():
            spans.append((start, end, kind))
        pos = end
    for m in _FORMAT_RX.finditer(folded):
        if re.match(r"\s+ou\b", folded[m.end():]):
            continue  # "em PDF ou planilha" é alternativa aberta, não restrição
        if any(s <= m.start() < e for s, e, _ in spans):
            continue
        spans.append((m.start(), m.end(), "formato"))
    return sorted(spans)


def _inside(pos: int, spans: list[tuple[int, int, str]], kinds: tuple[str, ...]) -> bool:
    return any(s <= pos < e and k in kinds for s, e, k in spans)


def _previous_word(folded: str, pos: int) -> str | None:
    for word in reversed(re.findall(r"[\w-]+", folded[:pos])[-4:]):
        if word not in ARTICLES:
            return word
    return None


def _alternatives(folded: str, spans: list[tuple[int, int, str]]) -> list[tuple[int, int, list[str]]]:
    found = []
    for m in re.finditer(r"\b([\w-]+) ou ([\w-]+)\b", folded):
        if _inside(m.start(), spans, ("proibicao", "escopo", "limite", "requisito")):
            continue  # "sem rede ou instalação" proíbe as duas coisas; não é escolha
        a, b = m.group(1), m.group(2)
        if a in _STOPWORDS or b in _STOPWORDS:
            continue
        found.append((m.start(), m.end(), [a, b]))
    return found


def analyze_intent(text: str, context: Mapping[str, Any] | None = None) -> IntentAnalysis:
    """Analisa um pedido por regra. `context` pode responder perguntas.

    Chaves reconhecidas em `context`: ``objetivo`` (str), ``referente`` (str),
    ``entregaveis`` (lista de str), ``criterio`` (str), ``escolha`` (str) e
    ``restricoes`` (lista de str). Outras chaves são ignoradas.
    """
    original = text or ""
    folded = _fold_aligned(original)
    ctx = dict(context or {})
    answered: list[dict[str, Any]] = []

    spans = _restriction_spans(original, folded)
    alternatives = _alternatives(folded, spans)

    # ---- ações
    hits = sorted((m.start(), m.end(), name) for name, rx in _ACTION_RX.items() for m in rx.finditer(folded)
                  if not _inside(m.start(), spans, ("proibicao",)))
    distinct_actions = list(dict.fromkeys(name for _, _, name in hits))

    # ---- entregáveis e alvos
    deliverables: list[Deliverable] = []
    targets: list[str] = []
    seen: set[str] = set()

    def add(name: str, evidence: str, kind: str, origin: str = "texto") -> None:
        if name not in seen:
            seen.add(name)
            deliverables.append(Deliverable(name, origin, evidence, kind))

    blocked = ("proibicao", "escopo")
    in_alternative = lambda p: any(s <= p < e for s, e, _ in alternatives)  # noqa: E731
    candidates: list[tuple[int, str, str, str]] = []
    for m in _FILE_RX.finditer(folded):
        candidates.append((m.start(), f"arquivo {original[m.start(1):m.end(1)]}", original[m.start(1):m.end(1)], "arquivo"))
    file_ranges = [(m.start(), m.end()) for m in _FILE_RX.finditer(folded)]
    for rx, name in _DELIVERABLE_RX:
        for m in rx.finditer(folded):
            if any(s <= m.start() < e for s, e in file_ranges):
                continue
            candidates.append((m.start(), name, original[m.start():m.end()], "substantivo"))
    for pos, name, evidence, kind in sorted(candidates):
        if _inside(pos, spans, blocked) or in_alternative(pos):
            continue
        if _previous_word(folded, pos) in TARGET_PREPOSITIONS:
            if name not in targets:
                targets.append(name)
            continue
        add(name, evidence, kind)
    for _, _, action in hits:
        if action in DELIVERABLE_FROM_ACTION:
            add(DELIVERABLE_FROM_ACTION[action], action, "derivado_do_verbo")

    # ---- objetivo
    recognized = bool(hits or deliverables or targets or spans)
    if hits:
        start, end, action = hits[0]
        stops = [s for s, _, k in spans if s >= end and k != "formato"]
        obj_end = min([_clause_end(folded, end)] + stops)
        obj = original[end:obj_end].strip(" ,;:")
        words = [w for w in re.findall(r"[\w-]+", _fold_aligned(obj))]
        vague = not words or all(w in VAGUE_REFERENTS for w in words)
        objective = Objective("vago" if vague else "definido", action, obj or None,
                              original[start:obj_end].strip(" ,;:"), "texto",
                              [original[start:end]])
    elif ctx.get("objetivo"):
        objective = Objective("definido", None, None, str(ctx["objetivo"]), "contexto", ["contexto.objetivo"])
        answered.append({"question_id": "acao", "context_key": "objetivo", "value": ctx["objetivo"]})
    else:
        objective = Objective("indefinido", origin="nenhuma")

    # ---- restrições
    explicit = [Restriction(original[s:e].strip(), "explicita", k) for s, e, k in spans]
    explicit_folded = " ".join(_fold_aligned(r.text) for r in explicit)
    implicit: list[Restriction] = []
    for rule in IMPLICIT_RULES:
        m = re.search(rule["trigger"], folded)
        if not m or (rule.get("also") and not re.search(rule["also"], folded)):
            continue
        if re.search(rule["skip_if"], explicit_folded):
            continue  # o usuário já tratou do assunto; a inferência seria redundante
        implicit.append(Restriction(rule["text"], "inferida", rule["id"], rule["rule"],
                                    original[m.start():m.end()]))
    if len(_PT_WORDS_RX.findall(folded)) >= 2 and not _EXPLICIT_LANGUAGE_RX.search(folded):
        implicit.append(Restriction("Responder em português.", "inferida", "idioma",
                                    "o pedido foi escrito em português", "idioma do texto"))
    context_restrictions = [Restriction(str(r), "contexto", "contexto") for r in ctx.get("restricoes") or []]

    # ---- complexidade
    critical = [reason for reason, p, also in CRITICAL_RULES
                if re.search(p, folded) and (also is None or re.search(also, folded))]
    complex_reasons: list[str] = []
    if _COMPLEX_RX.search(folded):
        complex_reasons.append(f"termo de escopo amplo: {_COMPLEX_RX.search(folded).group(0)}")
    if len(deliverables) >= 3:
        complex_reasons.append(f"{len(deliverables)} entregáveis")
    if len(distinct_actions) >= 2:
        complex_reasons.append(f"{len(distinct_actions)} ações distintas: {', '.join(distinct_actions)}")
    if len(re.findall(r"\w+", folded)) > 60:
        complex_reasons.append("pedido longo (mais de 60 palavras)")
    if critical:
        complexity, reasons = "critica", critical
    elif complex_reasons:
        complexity, reasons = "complexa", complex_reasons
    else:
        complexity, reasons = "simples", []

    # ---- perguntas
    questions: list[Question] = []
    if objective.status == "indefinido":
        if not recognized:
            questions.append(Question("objetivo", "Não consegui identificar o pedido. Pode descrever o que precisa?",
                                      "nenhuma ação, entregável ou restrição reconhecida no texto"))
        else:
            questions.append(Question("acao", "O que deve ser feito? O texto não traz uma ação reconhecível.",
                                      "sem ação, qualquer entregável seria suposição"))
    if objective.status == "vago":
        if ctx.get("referente"):
            objective.resolved_object = str(ctx["referente"])
            answered.append({"question_id": "referente", "context_key": "referente", "value": ctx["referente"]})
        else:
            questions.append(Question("referente", f"A que se refere \"{objective.object or objective.text}\"?",
                                      "o objeto da ação é vago; leituras diferentes levam a trabalhos diferentes"))
    if recognized and not deliverables:
        if ctx.get("entregaveis"):
            for item in ctx["entregaveis"]:
                add(str(item), "contexto.entregaveis", "contexto", "contexto")
            answered.append({"question_id": "entregavel", "context_key": "entregaveis", "value": list(ctx["entregaveis"])})
        else:
            questions.append(Question("entregavel", "O que você espera receber ao final?",
                                      "o texto não cita entregável; inventar um seria suposição"))
    if objective.action in VAGUE_ACTIONS and not _CRITERION_RX.search(folded):
        if ctx.get("criterio"):
            answered.append({"question_id": "criterio", "context_key": "criterio", "value": ctx["criterio"]})
        else:
            questions.append(Question("criterio", f"Como saber que ficou bom? \"{objective.action}\" sem critério "
                                      "admite resultados diferentes.", "verbo de melhoria sem critério de aceite"))
    for i, (_, _, readings) in enumerate(alternatives, 1):
        escolha = _fold_aligned(str(ctx.get("escolha", "")))
        if escolha and any(r in escolha for r in readings):
            answered.append({"question_id": f"escolha_{i}", "context_key": "escolha", "value": ctx["escolha"]})
            continue
        questions.append(Question(f"escolha_{i}", f"Qual das opções: {' ou '.join(readings)}?",
                                  "alternativa aberta no pedido; cada leitura gera um resultado diferente",
                                  readings))

    # ---- status e confiança
    if objective.status == "indefinido" and not recognized:
        status, confidence = "indefinida", "baixa"
    elif questions:
        status = "parcial"
        confidence = "baixa" if objective.status == "indefinido" else "media"
    else:
        status = "definida"
        confidence = "alta" if objective.origin == "texto" and any(d.origin == "texto" for d in deliverables) else "media"

    return IntentAnalysis(
        request=original, status=status, confidence=confidence, objective=objective,
        deliverables=deliverables, targets=targets,
        explicit_restrictions=explicit, implicit_restrictions=implicit, context_restrictions=context_restrictions,
        complexity=complexity, complexity_reasons=reasons,
        requires_human_validation=complexity == "critica", human_validation_reasons=list(critical),
        questions=questions, answered_by_context=answered, task=classify_goal(original).to_dict(),
    )
