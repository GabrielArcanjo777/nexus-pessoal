"""Smart Model Router — recomenda modelo antes de executar (plano mestre §3.12, etapa 5B.5).

O que este módulo faz: recebe um perfil de tarefa e um catálogo de modelos
**injetado**, e devolve até três opções (principal, equilibrada, econômica), a
recomendação da estratégia escolhida e o motivo e a base de cada escolha.

O que ele não faz, por regra e não por acaso:

* não fala com provedor nem com rede; não executa nada; não grava nada;
* não recomenda modelo que o catálogo não diga estar disponível (`available is True`);
* não inventa modelo, preço, janela, latência ou desempenho: ausente fica
  ``None`` internamente e ``"desconhecido"`` na saída, nunca ``0``;
* não completa a lista: com uma ou nenhuma opção, diz isso;
* não troca para modelo inferior sozinho — nem por limite de custo, nem por erro.
  Nesses casos o resultado fica ``BLOQUEADO``/``PRECISA_CONFIRMACAO`` e quem
  escolhe é o humano;
* não afirma que um modelo é *melhor* sem histórico medido suficiente dos dois.
  Nível declarado pelo catálogo é base de ordenação, não prova de superioridade.

Dependências: o catálogo (Model Registry) e a inteligência de domínio vivem em
outras branches ainda não integradas. Aqui só se define a interface mínima
esperada (`ModelCatalog`, `PerformanceHistory`, `DomainAdvisor`). Qualquer
implementação que a cumpra serve; entradas podem ser objetos com atributos ou
dicionários.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Mapping, Protocol, runtime_checkable

UNKNOWN = "desconhecido"

# ------------------------------------------------------------------ estratégias
QUALIDADE_MAXIMA = "qualidade_maxima"
EQUILIBRADO = "equilibrado"
ECONOMICO = "economico"
DEFAULT_STRATEGY = QUALIDADE_MAXIMA

STRATEGIES: dict[str, str] = {
    QUALIDADE_MAXIMA: ("Padrão. Modelo e execução mais adequados à tarefa, com mais liberdade de "
                       "consumo dentro dos limites e aprovações configurados."),
    EQUILIBRADO: "Alta qualidade com consumo e tempo otimizados.",
    ECONOMICO: "Reduz custo mantendo qualidade aceitável; avisa quando houver perda relevante.",
}

#: Papel da opção que cada estratégia recomenda.
ROLE_FOR_STRATEGY = {QUALIDADE_MAXIMA: "principal", EQUILIBRADO: "equilibrada", ECONOMICO: "economica"}

# ------------------------------------------------------------------ status
OK = "OK"
SEM_OPCOES = "SEM_OPCOES"
SEM_OPCAO_PARA_ESTRATEGIA = "SEM_OPCAO_PARA_ESTRATEGIA"
BLOQUEADO_LIMITE_CUSTO = "BLOQUEADO_LIMITE_CUSTO"
PRECISA_CONFIRMACAO = "PRECISA_CONFIRMACAO"

#: Perfis de partida do plano (§3.12): capacidades enfatizadas por tipo de tarefa.
#: São ênfase, não exigência, e devem ser confirmados por avaliação.
TASK_EMPHASIS: dict[str, tuple[str, ...]] = {
    "classificacao": ("speed",),
    "resumo": ("long_context",),
    "redacao": ("writing",),
    "documentacao": ("writing",),
    "implementacao": ("coding", "reasoning"),
    "correcao": ("coding", "reasoning"),
    "revisao": ("coding", "reasoning"),
    "diagnostico": ("reasoning",),
    "arquitetura": ("reasoning",),
    "decisao": ("reasoning",),
    "planejamento": ("reasoning",),
    "pesquisa": ("tools", "research"),
    "seguranca": ("reasoning", "tools"),
}

COMPLEXITIES = ("simples", "intermediaria", "complexa", "critica")


# ------------------------------------------------------------------ interfaces injetadas
@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """Forma mínima que o router espera de cada modelo do catálogo.

    Todo campo opcional ``None`` significa *desconhecido*. ``0`` é um valor real
    (por exemplo, modelo local sem cobrança), nunca um substituto de ausente.
    """

    model_id: str
    provider: str | None = None
    available: bool | None = None
    capabilities: frozenset[str] | None = None
    #: nível declarado de 1 a 5 por capacidade; ausente = desconhecido.
    capability_levels: Mapping[str, int] | None = None
    context_window: int | None = None
    input_price_per_million: float | None = None
    output_price_per_million: float | None = None
    currency: str | None = None
    reliability: float | None = None          # 0..1, declarada ou medida pelo catálogo
    typical_latency_s: float | None = None
    source: str | None = None
    verified_at: str | None = None            # data ISO da última verificação


@runtime_checkable
class ModelCatalog(Protocol):
    def list_models(self) -> Iterable[Any]:
        """Entradas com os campos de `CatalogEntry` (objeto ou dict)."""


@dataclass(frozen=True, slots=True)
class PerformanceStats:
    samples: int
    mean_score: float | None = None           # 0..1
    success_rate: float | None = None         # 0..1
    source: str | None = None


@runtime_checkable
class PerformanceHistory(Protocol):
    def stats_for(self, model_id: str, task_type: str) -> PerformanceStats | None: ...


@runtime_checkable
class DomainAdvisor(Protocol):
    def capabilities_for(self, domain: str) -> Iterable[str] | None: ...


# ------------------------------------------------------------------ perfil da tarefa
@dataclass(slots=True)
class TaskProfile:
    task_type: str
    domain: str | None = None
    complexity: str | None = None             # None = desconhecida -> tratamento cuidadoso
    reasoning: bool = False
    coding: bool = False
    multimodal: bool = False
    tools: bool = False
    research: bool = False
    estimated_input_tokens: int | None = None
    estimated_output_tokens: int | None = None
    error_sensitivity: str | None = None      # baixa | media | alta
    max_latency_s: float | None = None
    max_cost: float | None = None
    signals: list[str] = field(default_factory=list)

    def required_capabilities(self) -> set[str]:
        flags = {"reasoning": self.reasoning, "coding": self.coding, "multimodal": self.multimodal,
                 "tools": self.tools, "research": self.research}
        return {name for name, on in flags.items() if on}

    def effective_complexity(self) -> str:
        # Na dúvida sobre risco, o tratamento mais cuidadoso (§3.12).
        return self.complexity if self.complexity in COMPLEXITIES else "complexa"

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_type": self.task_type, "domain": self.domain or UNKNOWN,
            "complexity": self.complexity or UNKNOWN,
            "complexity_used": self.effective_complexity(),
            "required_capabilities": sorted(self.required_capabilities()),
            "estimated_input_tokens": _show(self.estimated_input_tokens),
            "estimated_output_tokens": _show(self.estimated_output_tokens),
            "error_sensitivity": self.error_sensitivity or UNKNOWN,
            "max_latency_s": _show(self.max_latency_s), "max_cost": _show(self.max_cost),
            "signals": list(self.signals),
        }


def profile_from_goal(goal: str, **overrides: Any) -> TaskProfile:
    """Perfil a partir do objetivo, usando o `classify_goal` existente. Tudo corrigível."""
    from .adaptive import classify_goal

    c = classify_goal(goal)
    profile = TaskProfile(task_type=c.task_type, signals=list(c.signals))
    if c.task_type in ("implementacao", "correcao", "revisao"):
        profile.coding = True
    for key, value in overrides.items():
        if not hasattr(profile, key):
            raise TypeError(f"campo de perfil inexistente: {key}")
        setattr(profile, key, value)
    return profile


# ------------------------------------------------------------------ saída
@dataclass(slots=True)
class ModelOption:
    model_id: str
    provider: str | None
    roles: list[str]
    estimated_cost: float | None
    currency: str | None
    quality_score: float | None
    quality_basis: list[str]
    context_window: int | None
    typical_latency_s: float | None
    source: str | None
    verified_at: str | None
    advantages: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    within_cost_limit: bool | None = None     # None = limite não verificável ou inexistente

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id, "provider": self.provider or UNKNOWN, "roles": list(self.roles),
            "estimated_cost": _show(self.estimated_cost), "currency": self.currency or UNKNOWN,
            "quality_score": _show(self.quality_score), "quality_basis": list(self.quality_basis),
            "context_window": _show(self.context_window),
            "typical_latency_s": _show(self.typical_latency_s),
            "source": self.source or UNKNOWN, "verified_at": self.verified_at or UNKNOWN,
            "advantages": list(self.advantages), "limitations": list(self.limitations),
            "within_cost_limit": _show(self.within_cost_limit),
        }


@dataclass(slots=True)
class Recommendation:
    status: str
    strategy: str
    task: TaskProfile
    options: list[ModelOption]
    recommended: str | None
    reason: str
    basis: list[str]
    warnings: list[str] = field(default_factory=list)
    excluded: dict[str, list[str]] = field(default_factory=dict)
    by_strategy: dict[str, str | None] = field(default_factory=dict)
    claims_superiority: bool = False
    needs_human_choice: bool = True           # o usuário aceita ou escolhe outro (§3.12)

    def option(self, role: str) -> ModelOption | None:
        return next((o for o in self.options if role in o.roles), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "strategy": self.strategy, "strategies": dict(STRATEGIES),
            "default_strategy": DEFAULT_STRATEGY, "task": self.task.to_dict(),
            "options": [o.to_dict() for o in self.options], "option_count": len(self.options),
            "recommended": self.recommended, "reason": self.reason, "basis": list(self.basis),
            "warnings": list(self.warnings),
            "excluded": {k: list(v) for k, v in self.excluded.items()},
            "by_strategy": dict(self.by_strategy), "claims_superiority": self.claims_superiority,
            "needs_human_choice": self.needs_human_choice,
        }


@dataclass(slots=True)
class FailureDecision:
    """O que fazer quando o modelo escolhido falha: parar e perguntar, nunca trocar sozinho."""

    action: str
    failed_model: str
    error: str
    alternatives: list[str]
    message: str
    automatic_switch: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "failed_model": self.failed_model, "error": self.error,
                "alternatives": list(self.alternatives), "message": self.message,
                "automatic_switch": self.automatic_switch}


# ------------------------------------------------------------------ router
class ModelRouter:
    def __init__(self, catalog: ModelCatalog, *, history: PerformanceHistory | None = None,
                 domain_advisor: DomainAdvisor | None = None, min_samples: int = 20,
                 quality_tolerance: float = 0.10, stale_after_days: int = 90,
                 today: date | None = None) -> None:
        if min_samples < 1:
            raise ValueError("min_samples precisa ser >= 1")
        self.catalog = catalog
        self.history = history
        self.domain_advisor = domain_advisor
        self.min_samples = min_samples
        self.quality_tolerance = quality_tolerance
        self.stale_after_days = stale_after_days
        self.today = today

    # ---------------------------------------------------------------- público
    def recommend(self, task: TaskProfile, strategy: str | None = None) -> Recommendation:
        strategy = strategy or DEFAULT_STRATEGY
        if strategy not in STRATEGIES:
            raise ValueError(f"estratégia desconhecida: {strategy}; use uma de {sorted(STRATEGIES)}")
        warnings: list[str] = []
        excluded: dict[str, list[str]] = {}

        try:
            raw = list(self.catalog.list_models() or [])
        except Exception as exc:  # catálogo falhou: nada é inventado no lugar
            return self._empty(task, strategy, f"o catálogo falhou ao listar modelos: {exc}",
                               ["catálogo indisponível"], warnings, excluded)

        entries: list[CatalogEntry] = []
        for item in raw:
            entry, problem = _coerce(item)
            if entry is None:
                warnings.append(f"entrada de catálogo ignorada: {problem}")
                continue
            if problem:
                warnings.append(f"{entry.model_id}: {problem}")
            entries.append(entry)
        if not entries:
            return self._empty(task, strategy, "o catálogo não tem nenhum modelo; não há o que recomendar",
                               ["catálogo vazio"], warnings, excluded)

        emphasis = self._emphasis(task, warnings)
        required = task.required_capabilities()
        needed_window = _needed_window(task)
        if needed_window is None:
            warnings.append("tokens estimados desconhecidos: não foi possível verificar a janela de contexto")

        eligible: list[CatalogEntry] = []
        for e in entries:
            reasons = self._exclusion_reasons(e, required, needed_window)
            if reasons:
                excluded[e.model_id] = reasons
            else:
                eligible.append(e)
        if not eligible:
            return self._empty(task, strategy, "nenhum modelo disponível atende aos requisitos da tarefa",
                               ["requisitos: " + (", ".join(sorted(required)) or "nenhum declarado")],
                               warnings, excluded)

        scored = [self._score(e, task, emphasis) for e in eligible]
        options, notes = self._pick_options(scored, task)
        warnings.extend(notes)
        for opt in options:
            warnings.extend(self._staleness(opt))

        by_strategy = {s: (o.model_id if (o := _by_role(options, r)) else None)
                       for s, r in ROLE_FOR_STRATEGY.items()}
        claims, comparison = self._superiority(options, task)
        basis = self._basis(options, emphasis, comparison)

        if len(options) == 1:
            warnings.append("só há 1 opção disponível que atende à tarefa; a lista não foi completada")

        role = ROLE_FOR_STRATEGY[strategy]
        chosen = _by_role(options, role)
        if chosen is None:
            return Recommendation(
                SEM_OPCAO_PARA_ESTRATEGIA, strategy, task, options, None,
                f"não há base para uma opção '{role}' nesta tarefa; a estratégia não foi trocada "
                "por outra em silêncio — escolha outra estratégia ou outra opção listada",
                basis, warnings, excluded, by_strategy, claims)

        status, reason = self._check_limit(chosen, options, task, strategy)
        if status != OK:
            return Recommendation(status, strategy, task, options, None, reason, basis, warnings,
                                  excluded, by_strategy, claims)
        return Recommendation(OK, strategy, task, options, chosen.model_id,
                              self._reason(chosen, strategy, task, comparison), basis, warnings,
                              excluded, by_strategy, claims)

    def on_failure(self, recommendation: Recommendation, failed_model: str, error: str) -> FailureDecision:
        """Falha de execução não vira troca automática para outro (possivelmente inferior) modelo."""
        alternatives = [o.model_id for o in recommendation.options if o.model_id != failed_model]
        message = (f"o modelo {failed_model} falhou ({error}). Nada foi trocado automaticamente. "
                   + ("Alternativas listadas para escolha humana: " + ", ".join(alternatives)
                      if alternatives else "Não há alternativa disponível na recomendação."))
        return FailureDecision("parar_e_perguntar", failed_model, error, alternatives, message)

    # ---------------------------------------------------------------- etapas
    def _empty(self, task, strategy, reason, basis, warnings, excluded) -> Recommendation:
        return Recommendation(SEM_OPCOES, strategy, task, [], None, reason, basis, warnings, excluded,
                              {s: None for s in STRATEGIES})

    def _emphasis(self, task: TaskProfile, warnings: list[str]) -> list[str]:
        emphasis = list(TASK_EMPHASIS.get(task.task_type, ()))
        if not emphasis:
            warnings.append(f"tipo de tarefa '{task.task_type}' sem perfil de partida; ordenação usa só "
                            "capacidades exigidas e confiabilidade")
        if task.effective_complexity() in ("complexa", "critica") and "reasoning" not in emphasis:
            emphasis.append("reasoning")
        if task.domain:
            hints = None
            if self.domain_advisor is not None:
                try:
                    hints = self.domain_advisor.capabilities_for(task.domain)
                except Exception as exc:
                    warnings.append(f"orientação de domínio falhou: {exc}")
            if hints:
                emphasis.extend(h for h in hints if h not in emphasis)
            else:
                warnings.append(f"domínio '{task.domain}' sem orientação registrada")
        for cap in task.required_capabilities():
            if cap not in emphasis:
                emphasis.append(cap)
        return emphasis

    def _exclusion_reasons(self, e: CatalogEntry, required: set[str], window: int | None) -> list[str]:
        reasons = []
        if e.available is not True:
            reasons.append("indisponível segundo o catálogo" if e.available is False
                           else "disponibilidade desconhecida no catálogo")
        if required:
            if e.capabilities is None:
                reasons.append("capacidades não declaradas no catálogo")
            else:
                missing = sorted(required - set(e.capabilities))
                if missing:
                    reasons.append("não declara: " + ", ".join(missing))
        if window is not None:
            if e.context_window is None:
                reasons.append(f"janela de contexto desconhecida; não é possível garantir {window} tokens")
            elif e.context_window < window:
                reasons.append(f"janela de {e.context_window} tokens < {window} necessários "
                               "(contexto obrigatório não é cortado)")
        return reasons

    def _score(self, e: CatalogEntry, task: TaskProfile, emphasis: list[str]) -> "_Scored":
        components: list[float] = []
        basis: list[str] = []
        unknown: list[str] = []
        levels = e.capability_levels or {}
        for cap in emphasis:
            level = levels.get(cap)
            if isinstance(level, (int, float)) and 1 <= level <= 5:
                components.append(level / 5)
                basis.append(f"{cap}: nível {level}/5 declarado pelo catálogo")
            else:
                unknown.append(cap)
        if unknown:
            basis.append("nível desconhecido para: " + ", ".join(unknown))
        if e.reliability is not None and 0 <= e.reliability <= 1:
            components.append(e.reliability)
            basis.append(f"confiabilidade {e.reliability:.2f} segundo o catálogo")
        else:
            basis.append("confiabilidade desconhecida")
        stats = self._stats(e.model_id, task.task_type)
        measured: float | None = None
        if stats is None:
            basis.append("sem histórico de desempenho")
        elif stats.samples < self.min_samples:
            basis.append(f"histórico insuficiente (n={stats.samples} < {self.min_samples}); não usado")
        else:
            measured = stats.mean_score if stats.mean_score is not None else stats.success_rate
            if measured is not None:
                components.append(measured)
                basis.append(f"desempenho medido {measured:.2f} em {stats.samples} execuções"
                             + (f" ({stats.source})" if stats.source else ""))
        quality = sum(components) / len(components) if components else None
        return _Scored(e, quality, basis, _cost(e, task), measured, stats)

    def _stats(self, model_id: str, task_type: str) -> PerformanceStats | None:
        if self.history is None:
            return None
        try:
            return self.history.stats_for(model_id, task_type)
        except Exception:
            return None

    def _pick_options(self, scored: list["_Scored"], task: TaskProfile) -> tuple[list[ModelOption], list[str]]:
        notes: list[str] = []
        by_quality = sorted(scored, key=lambda s: (s.quality is None, -(s.quality or 0), s.entry.model_id))
        principal = by_quality[0]
        known_q = [s for s in scored if s.quality is not None]
        if not known_q:
            notes.append("nenhum candidato tem nível, confiabilidade ou histórico conhecidos: a ordem entre "
                         "eles não tem base e deve ser decidida por uma pessoa")
        elif len(known_q) < len(scored):
            notes.append("há candidatos sem qualidade conhecida; eles foram ordenados depois dos conhecidos, "
                         "o que não prova que sejam piores")

        if principal.quality is not None:
            tied = [s.entry.model_id for s in known_q
                    if s is not principal and abs(s.quality - principal.quality) < 1e-9]
            if tied:
                notes.append(f"empate de qualidade estimada entre {principal.entry.model_id} e "
                             f"{', '.join(tied)}; o desempate por identificador não tem base de qualidade")

        roles: dict[str, _Scored] = {"principal": principal}

        if principal.quality is not None:
            floor = principal.quality - self.quality_tolerance
            acceptable = [s for s in known_q if s.quality >= floor]
            others = [s for s in acceptable if s is not principal] or [principal]
            roles["equilibrada"] = sorted(others, key=lambda s: (
                s.cost is None, s.cost if s.cost is not None else 0,
                s.entry.typical_latency_s is None, s.entry.typical_latency_s or 0,
                -(s.quality or 0), s.entry.model_id))[0]
        else:
            notes.append("opção equilibrada não determinável: qualidade da principal desconhecida")

        priced = [s for s in scored if s.cost is not None]
        if priced:
            roles["economica"] = sorted(priced, key=lambda s: (
                s.cost, s.quality is None, -(s.quality or 0), s.entry.model_id))[0]
        else:
            notes.append("opção econômica não determinável: custo desconhecido em todos os candidatos")

        options: dict[str, ModelOption] = {}
        for role in ("principal", "equilibrada", "economica"):
            s = roles.get(role)
            if s is None:
                continue
            if s.entry.model_id in options:
                options[s.entry.model_id].roles.append(role)
                continue
            options[s.entry.model_id] = self._option(s, role, principal, task)
        return list(options.values()), notes

    def _option(self, s: "_Scored", role: str, principal: "_Scored", task: TaskProfile) -> ModelOption:
        e = s.entry
        adv: list[str] = []
        lim: list[str] = []
        if e.context_window is not None:
            adv.append(f"janela de {e.context_window} tokens")
        if s.cost is None:
            lim.append("custo estimado desconhecido (preço ou tokens ausentes)")
        if e.typical_latency_s is None:
            lim.append("latência desconhecida")
        elif task.max_latency_s is not None and e.typical_latency_s > task.max_latency_s:
            lim.append(f"latência típica {e.typical_latency_s}s acima do esperado ({task.max_latency_s}s)")
        if s is not principal:
            if s.quality is None:
                lim.append("qualidade não verificável em relação à principal")
            elif principal.quality is not None and s.quality < principal.quality - self.quality_tolerance:
                lim.append("perda relevante de qualidade estimada em relação à principal")
        if task.effective_complexity() == "critica" and e.reliability is None:
            lim.append("tarefa crítica com confiabilidade desconhecida: exige revisão humana")
        within = None
        if task.max_cost is not None and s.cost is not None:
            within = s.cost <= task.max_cost
            if not within:
                lim.append(f"custo estimado {s.cost:.6f} acima do limite {task.max_cost}")
        return ModelOption(e.model_id, e.provider, [role], s.cost, e.currency, s.quality, list(s.basis),
                           e.context_window, e.typical_latency_s, e.source, e.verified_at, adv, lim, within)

    def _superiority(self, options: list[ModelOption], task: TaskProfile) -> tuple[bool, str]:
        principal = _by_role(options, "principal")
        if principal is None or len(options) < 2:
            return False, "sem comparação: menos de duas opções"
        mine = self._stats(principal.model_id, task.task_type)
        if mine is None or mine.samples < self.min_samples:
            return False, ("sem histórico suficiente para afirmar que um modelo é melhor que outro; "
                           "a ordem reflete dados declarados pelo catálogo")
        for other in options:
            if other is principal:
                continue
            theirs = self._stats(other.model_id, task.task_type)
            if theirs is None or theirs.samples < self.min_samples:
                return False, (f"sem histórico suficiente de {other.model_id} para comparar; "
                               "nenhuma afirmação de superioridade")
        return True, (f"desempenho medido em ≥{self.min_samples} execuções por modelo neste tipo de tarefa")

    def _basis(self, options: list[ModelOption], emphasis: list[str], comparison: str) -> list[str]:
        basis = ["capacidades enfatizadas: " + (", ".join(emphasis) or "nenhuma"), comparison]
        sources = sorted({o.source for o in options if o.source})
        basis.append("fontes do catálogo: " + (", ".join(sources) if sources else UNKNOWN))
        return basis

    def _check_limit(self, chosen: ModelOption, options: list[ModelOption], task: TaskProfile,
                     strategy: str) -> tuple[str, str]:
        if task.max_cost is None:
            return OK, ""
        if chosen.estimated_cost is None:
            return PRECISA_CONFIRMACAO, (
                f"o custo de {chosen.model_id} é desconhecido e o limite de {task.max_cost} não pode ser "
                "verificado; confirme antes de executar")
        if chosen.estimated_cost > task.max_cost:
            cheaper = [o.model_id for o in options if o is not chosen and o.within_cost_limit is True]
            return BLOQUEADO_LIMITE_CUSTO, (
                f"{chosen.model_id} (estratégia {strategy}) estima {chosen.estimated_cost:.6f}, acima do limite "
                f"de {task.max_cost}. Não houve troca para modelo inferior. Aumente o limite ou escolha "
                "explicitamente outra opção" + (f" ({', '.join(cheaper)})" if cheaper else ""))
        return OK, ""

    def _reason(self, chosen: ModelOption, strategy: str, task: TaskProfile, comparison: str) -> str:
        what = {QUALIDADE_MAXIMA: "maior qualidade estimada entre os disponíveis",
                EQUILIBRADO: "qualidade dentro da tolerância da principal com menor custo/latência conhecidos",
                ECONOMICO: "menor custo estimado conhecido"}[strategy]
        cost = "custo " + (f"{chosen.estimated_cost:.6f} {chosen.currency or ''}".strip()
                           if chosen.estimated_cost is not None else UNKNOWN)
        return (f"{chosen.model_id}: {what} para '{task.task_type}' "
                f"(complexidade {task.effective_complexity()}); {cost}; {comparison}")

    def _staleness(self, opt: ModelOption) -> list[str]:
        if not opt.verified_at:
            return [f"{opt.model_id}: data de verificação do catálogo desconhecida"]
        try:
            verified = date.fromisoformat(opt.verified_at[:10])
        except ValueError:
            return [f"{opt.model_id}: data de verificação ilegível ({opt.verified_at})"]
        age = ((self.today or date.today()) - verified).days
        if age > self.stale_after_days:
            return [f"{opt.model_id}: dado do catálogo antigo ({age} dias desde {verified.isoformat()})"]
        return []


# ------------------------------------------------------------------ auxiliares
@dataclass(slots=True)
class _Scored:
    entry: CatalogEntry
    quality: float | None
    basis: list[str]
    cost: float | None
    measured: float | None
    stats: PerformanceStats | None


def _show(value: Any) -> Any:
    return UNKNOWN if value is None else value


def _by_role(options: list[ModelOption], role: str) -> ModelOption | None:
    return next((o for o in options if role in o.roles), None)



def _needed_window(task: TaskProfile) -> int | None:
    if task.estimated_input_tokens is None:
        return None
    return task.estimated_input_tokens + (task.estimated_output_tokens or 0)


def _cost(e: CatalogEntry, task: TaskProfile) -> float | None:
    """Custo estimado. Qualquer parte desconhecida torna o total desconhecido — nunca zero."""
    if (e.input_price_per_million is None or e.output_price_per_million is None
            or task.estimated_input_tokens is None or task.estimated_output_tokens is None):
        return None
    return (task.estimated_input_tokens / 1_000_000 * e.input_price_per_million
            + task.estimated_output_tokens / 1_000_000 * e.output_price_per_million)


_FIELDS = tuple(CatalogEntry.__dataclass_fields__)


def _coerce(item: Any) -> tuple[CatalogEntry | None, str]:
    """Aceita `CatalogEntry`, dict ou objeto com atributos. Valor inválido vira desconhecido, com aviso."""
    if isinstance(item, CatalogEntry):
        data = {f: getattr(item, f) for f in _FIELDS}
    elif isinstance(item, Mapping):
        data = {f: item.get(f) for f in _FIELDS}
    else:
        data = {f: getattr(item, f, None) for f in _FIELDS}
    model_id = data.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None, "sem model_id"
    problems: list[str] = []
    for price in ("input_price_per_million", "output_price_per_million", "typical_latency_s"):
        v = data.get(price)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            problems.append(f"{price} inválido ({v!r}) tratado como desconhecido")
            data[price] = None
    v = data.get("context_window")
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v <= 0):
        problems.append(f"context_window inválido ({v!r}) tratado como desconhecido")
        data["context_window"] = None
    v = data.get("reliability")
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1):
        problems.append(f"reliability inválida ({v!r}) tratada como desconhecida")
        data["reliability"] = None
    if data.get("available") not in (True, False, None):
        problems.append(f"available não booleano ({data['available']!r}) tratado como desconhecido")
        data["available"] = None
    caps = data.get("capabilities")
    data["capabilities"] = frozenset(caps) if caps is not None else None
    levels = data.get("capability_levels")
    data["capability_levels"] = dict(levels) if isinstance(levels, Mapping) else None
    return CatalogEntry(**data), "; ".join(problems)
