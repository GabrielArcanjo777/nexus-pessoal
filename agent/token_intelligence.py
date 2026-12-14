"""Token Intelligence — economia de tokens que nunca sai do contexto obrigatório.

Excellence Engine §11 e plano mestre §3.12. Este módulo COMPLEMENTA o
`TaskContextCompiler` (agent/compiler.py) e o `FileCache` (agent/runtime.py);
não os substitui nem duplica:

- a seleção e o corte do complementar continuam no compiler. Aqui só se faz
  economia **sem perda** (deduplicação) e se mede antes e depois;
- o estimador é o mesmo `TokenEstimator`, e a estimativa de pacote segue a
  mesma regra de `_estimate_payload` (o que é renderizado, sem `omitted`);
- o bloqueio usa a mesma exceção, `ContextoObrigatorioNaoCabe`, para que
  servidor MCP, CLI e Gateway tratem os dois caminhos do mesmo jeito.

Regra inviolável: objetivo, restrições e gates humanos, requisitos, critérios
de aceitação, decisões vigentes e evidências exigidas nunca são descartados,
resumidos nem truncados para economizar. Se não cabem, a economia falha e o
envio é bloqueado. Toda otimização confere, contra a entrada, que nenhum item
obrigatório sumiu; se sumiu, levanta em vez de devolver o pacote.

O cache de resultados é isolado por projeto, invalidado quando fonte, modelo
ou contexto mudam, só serve resultado verificado (com evidência) e todo reuso
vem marcado e registrado — nunca silencioso.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .compiler import MANDATORY_SECTIONS, ContextoObrigatorioNaoCabe
from .context import TokenEstimator


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(value: Any) -> str:
    """SHA-256 estável de qualquer valor serializável (chaves ordenadas)."""
    if isinstance(value, bytes):
        dados = value
    elif isinstance(value, str):
        dados = value.encode("utf-8")
    else:
        dados = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(dados).hexdigest()


def _normalizar(texto: str) -> str:
    # Só espaço e caixa. Nada semântico: "Não apagar" e "Apagar" seguem distintos.
    return " ".join(str(texto).split()).casefold()


# ---------------------------------------------------------------- erros
class MandatoryContextViolation(RuntimeError):
    """Uma otimização removeu ou alterou item obrigatório. Nada é devolvido."""


class EconomiaRecusada(RuntimeError):
    """Economia proposta reduziria qualidade ou tocaria o obrigatório."""


# ---------------------------------------------------------------- estimativa
@dataclass(slots=True)
class Estimate:
    total_tokens: int
    mandatory_tokens: int
    by_section: dict[str, int]
    reserved_output: int = 0
    context_window: int | None = None
    max_tokens: int | None = None

    @property
    def fits_window(self) -> bool | None:
        if self.context_window is None:
            return None
        return self.total_tokens + self.reserved_output <= self.context_window

    @property
    def fits_budget(self) -> bool | None:
        if self.max_tokens is None:
            return None
        return self.total_tokens <= self.max_tokens

    def to_dict(self) -> dict[str, Any]:
        return {"total_tokens": self.total_tokens, "mandatory_tokens": self.mandatory_tokens,
                "by_section": dict(self.by_section), "reserved_output": self.reserved_output,
                "context_window": self.context_window, "max_tokens": self.max_tokens,
                "fits_window": self.fits_window, "fits_budget": self.fits_budget}


# ---------------------------------------------------------------- deduplicação
@dataclass(slots=True)
class DedupResult:
    kept: list[dict[str, Any]]
    removed: list[dict[str, Any]]


def deduplicate(entries: Iterable[Mapping[str, Any] | str]) -> DedupResult:
    """Remove duplicatas (mesmo texto, módulo espaço e caixa).

    Fica a **última** ocorrência — a mais recente, com a sua proveniência como
    `source` —, e a lista `provenance` acumula todas as proveniências distintas
    das ocorrências removidas. Assim nenhuma fonte se perde, só a repetição.
    """
    itens = [{"text": e} if isinstance(e, str) else dict(e) for e in entries]
    ultimo: dict[str, int] = {}
    for i, item in enumerate(itens):
        ultimo[_normalizar(item.get("text", ""))] = i
    proveniencias: dict[str, list[dict[str, Any]]] = {}
    for item in itens:
        chave = _normalizar(item.get("text", ""))
        fonte = item.get("source")
        if fonte and fonte not in proveniencias.setdefault(chave, []):
            proveniencias[chave].append(dict(fonte))
    kept, removed = [], []
    for i, item in enumerate(itens):
        chave = _normalizar(item.get("text", ""))
        if ultimo[chave] == i:
            kept.append({**item, "provenance": proveniencias.get(chave, [])})
        else:
            removed.append({"index": i, "text": item.get("text"), "source": item.get("source"),
                            "kept_as": ultimo[chave], "reason": "duplicata"})
    return DedupResult(kept, removed)


# ---------------------------------------------------------------- guarda de qualidade
@dataclass(slots=True)
class SavingDecision:
    strategy: str
    applied: bool
    reason: str
    tokens_before: int
    tokens_after: int

    @property
    def tokens_saved(self) -> int:
        return self.tokens_before - self.tokens_after if self.applied else 0

    def raise_if_refused(self) -> None:
        if not self.applied:
            raise EconomiaRecusada(f"{self.strategy}: {self.reason}")


def evaluate_saving(strategy: str, tokens_before: int, tokens_after: int, *, quality_before: float | None,
                    quality_after: float | None, touched_sections: Iterable[str] = ()) -> SavingDecision:
    """Decide se uma economia pode ser aplicada. Recusa por padrão.

    Recusa se tocar seção obrigatória, se não houver medida de qualidade antes e
    depois (economia sem medida é aposta), ou se a qualidade cair.
    """
    tocadas = [s for s in touched_sections if s in MANDATORY_SECTIONS]
    if tocadas:
        motivo = f"toca contexto obrigatório ({', '.join(tocadas)}); obrigatório não é economizável"
        return SavingDecision(strategy, False, motivo, tokens_before, tokens_after)
    if quality_before is None or quality_after is None:
        return SavingDecision(strategy, False, "sem medida de qualidade antes e depois", tokens_before, tokens_after)
    if quality_after < quality_before:
        motivo = f"qualidade cairia de {quality_before} para {quality_after}"
        return SavingDecision(strategy, False, motivo, tokens_before, tokens_after)
    if tokens_after > tokens_before:
        return SavingDecision(strategy, False, "não economiza", tokens_before, tokens_after)
    return SavingDecision(strategy, True, "sem perda de qualidade medida", tokens_before, tokens_after)


# ---------------------------------------------------------------- otimizador
@dataclass(slots=True)
class OptimizationResult:
    package: dict[str, Any]
    tokens_before: int
    tokens_after: int
    mandatory_tokens: int
    send_allowed: bool
    blocked_reason: str | None
    duplicates_removed: list[dict[str, Any]] = field(default_factory=list)
    decision: SavingDecision | None = None


class TokenIntelligence:
    """Estimativa e economia sem perda sobre pacotes do `TaskContextCompiler`."""

    def __init__(self, estimator: TokenEstimator | None = None):
        self.estimator = estimator or TokenEstimator()

    def _payload_tokens(self, package: Mapping[str, Any]) -> int:
        # Mesma regra de TaskContextCompiler._estimate_payload: `omitted` vira
        # uma linha só no Markdown e não conta item a item.
        return self.estimator.estimate({k: v for k, v in package.items() if k != "omitted"})

    def estimate(self, package: Mapping[str, Any], *, reserved_output: int = 0, context_window: int | None = None,
                 max_tokens: int | None = None) -> Estimate:
        """Estimativa antes da execução: total, só obrigatório e por seção."""
        secoes = package.get("sections") or {}
        minimo = {**{k: v for k, v in package.items() if k != "sections"},
                  "sections": {n: secoes[n] for n in MANDATORY_SECTIONS if n in secoes}}
        return Estimate(total_tokens=self._payload_tokens(package), mandatory_tokens=self._payload_tokens(minimo),
                        by_section={n: self.estimator.estimate(v) for n, v in secoes.items()},
                        reserved_output=reserved_output, context_window=context_window, max_tokens=max_tokens)

    def optimize(self, package: Mapping[str, Any], max_tokens: int) -> OptimizationResult:
        """Deduplica sem perda e decide se o envio pode seguir. Não muta a entrada.

        - Obrigatório não cabe em `max_tokens` → `ContextoObrigatorioNaoCabe`.
        - Cabe, mas o total não → `send_allowed=False`; nada é cortado aqui.
        - Qualquer item obrigatório some → `MandatoryContextViolation`.
        """
        original = copy.deepcopy(dict(package))
        antes = self.estimate(original, max_tokens=max_tokens)
        if antes.mandatory_tokens > max_tokens:
            raise ContextoObrigatorioNaoCabe(necessario=antes.mandatory_tokens, max_tokens=max_tokens,
                                             secoes=[n for n in MANDATORY_SECTIONS if original.get("sections", {}).get(n)])
        novo = copy.deepcopy(original)
        secoes = novo.get("sections") or {}
        removidos: list[dict[str, Any]] = []
        for nome, itens in secoes.items():
            r = deduplicate(itens)
            secoes[nome] = [k["text"] for k in r.kept]
            removidos += [{**x, "section": nome} for x in r.removed]
        # Complementar que repete obrigatório sai do complementar; o obrigatório fica.
        vistos = {_normalizar(t) for n in MANDATORY_SECTIONS for t in secoes.get(n, [])}
        for nome, itens in secoes.items():
            if nome in MANDATORY_SECTIONS:
                continue
            ficam = []
            for t in itens:
                if _normalizar(t) in vistos:
                    removidos.append({"section": nome, "text": t, "reason": "repete contexto obrigatório"})
                else:
                    ficam.append(t)
            secoes[nome] = ficam

        self._assert_mandatory_intact(original, novo)
        depois = self.estimate(novo, max_tokens=max_tokens)
        decisao = evaluate_saving("dedup", antes.total_tokens, depois.total_tokens,
                                  quality_before=1.0, quality_after=1.0)  # sem perda: invariante conferida acima
        if not decisao.applied:  # não deveria acontecer; se acontecer, entrega o original intacto
            novo, depois, removidos = original, antes, []
        permitido = depois.total_tokens <= max_tokens
        motivo = None if permitido else (
            f"pacote com ~{depois.total_tokens} tokens acima do teto {max_tokens} mesmo após economia sem perda; "
            "o corte do complementar é do TaskContextCompiler — recompilar com este teto. Envio bloqueado.")
        return OptimizationResult(novo, antes.total_tokens, depois.total_tokens, depois.mandatory_tokens,
                                  permitido, motivo, removidos, decisao)

    @staticmethod
    def _assert_mandatory_intact(antes: Mapping[str, Any], depois: Mapping[str, Any]) -> None:
        for nome in MANDATORY_SECTIONS:
            a = {_normalizar(t) for t in (antes.get("sections") or {}).get(nome, [])}
            d = {_normalizar(t) for t in (depois.get("sections") or {}).get(nome, [])}
            if a != d:
                raise MandatoryContextViolation(f"seção obrigatória '{nome}' perderia {len(a - d)} item(ns)")
        for chave in ("goal", "project", "notice", "role"):
            if antes.get(chave) != depois.get(chave):
                raise MandatoryContextViolation(f"campo '{chave}' alterado pela otimização")


# ---------------------------------------------------------------- cache de resultado
def _fingerprint_sources(sources: Mapping[str, Any] | Iterable[Any] | None) -> dict[str, str]:
    """Hash por fonte. Aceita {nome: conteúdo|Path} ou lista de caminhos."""
    if not sources:
        return {}
    itens = sources.items() if isinstance(sources, Mapping) else ((str(p), Path(p)) for p in sources)
    saida = {}
    for nome, valor in itens:
        if isinstance(valor, Path):
            saida[str(nome)] = fingerprint(valor.read_bytes()) if valor.is_file() else "<ausente>"
        else:
            saida[str(nome)] = fingerprint(valor)
    return saida


@dataclass(slots=True)
class _CacheEntry:
    project: str
    query: str
    result: Any
    model: str
    context_fp: str
    sources_fp: dict[str, str]
    verified: bool
    evidence: str | None
    created_at: str
    key: str


@dataclass(slots=True)
class CacheLookup:
    hit: bool
    reason: str
    result: Any = None
    reused: bool = False
    entry: _CacheEntry | None = None

    def as_delivery(self) -> dict[str, Any]:
        """O resultado reaproveitado, sempre com a marca de reuso e a evidência."""
        if not self.hit or self.entry is None:
            raise LookupError(f"nada a reaproveitar ({self.reason})")
        e = self.entry
        return {"result": self.result, "reused": True, "project": e.project, "model": e.model,
                "cached_at": e.created_at, "evidence": e.evidence, "cache_key": e.key,
                "reuse_notice": (f"Resultado REAPROVEITADO do cache ({e.created_at}, projeto {e.project}, "
                                 f"modelo {e.model}); fontes, modelo e contexto conferidos por hash; "
                                 f"verificação original: {e.evidence}.")}


class ResultCache:
    """Cache de resultados isolado por projeto.

    Diferença para `runtime.FileCache`: aquele indexa só pela query e por arquivos
    sob uma raiz, sem projeto, modelo ou contexto, e não exige verificação. Este
    é para resultado de modelo/agente e mora em memória (sem tocar no banco).
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], _CacheEntry] = {}
        self.reuse_log: list[dict[str, Any]] = []
        self.invalidations: list[dict[str, Any]] = []

    @staticmethod
    def _projeto(project: str) -> str:
        if not project or not str(project).strip():
            raise ValueError("cache exige projeto explícito; não há escopo global")
        return str(project).strip()

    def put(self, project: str, query: str, result: Any, *, model: str, context: Any,
            sources: Mapping[str, Any] | Iterable[Any] | None, verified: bool, evidence: str | None) -> str:
        project = self._projeto(project)
        if verified and not (evidence and str(evidence).strip()):
            raise ValueError("resultado verificado exige evidência da verificação")
        qfp = fingerprint(query)
        key = fingerprint({"project": project, "query": qfp, "model": model, "context": fingerprint(context)})
        self._entries[(project, qfp)] = _CacheEntry(project, query, copy.deepcopy(result), model, fingerprint(context),
                                                     _fingerprint_sources(sources), bool(verified), evidence, _agora(), key)
        return key

    def get(self, project: str, query: str, *, model: str, context: Any,
            sources: Mapping[str, Any] | Iterable[Any] | None) -> CacheLookup:
        project = self._projeto(project)
        chave = (project, fingerprint(query))
        entry = self._entries.get(chave)
        if entry is None:
            return CacheLookup(False, "miss")
        if entry.project != project:  # defesa em profundidade: nunca servir de outro projeto
            return CacheLookup(False, "project_mismatch")
        if not entry.verified:
            return CacheLookup(False, "not_verified")
        motivo = None
        if entry.model != model:
            motivo = "model_changed"
        elif entry.context_fp != fingerprint(context):
            motivo = "context_changed"
        elif entry.sources_fp != _fingerprint_sources(sources):
            motivo = "source_changed"
        if motivo:
            del self._entries[chave]
            self.invalidations.append({"project": project, "key": entry.key, "reason": motivo, "at": _agora()})
            return CacheLookup(False, motivo)
        self.reuse_log.append({"project": project, "key": entry.key, "model": model, "at": _agora()})
        return CacheLookup(True, "hit", copy.deepcopy(entry.result), True, entry)

    def invalidate_project(self, project: str) -> int:
        project = self._projeto(project)
        alvo = [k for k in self._entries if k[0] == project]
        for k in alvo:
            del self._entries[k]
        return len(alvo)


# ---------------------------------------------------------------- consumo
class UsageLedger:
    """Estimado × real por tarefa, modelo, agente, projeto e estratégia.

    Com `storage`, grava em `metrics` (que já passa pelo Redactor); sem ele,
    fica só em memória.
    """

    GROUPS = {"task": "task_id", "model": "model", "agent": "agent", "project": "project", "strategy": "strategy"}

    def __init__(self, storage: Any | None = None):
        self.storage = storage
        self.runs: dict[str, dict[str, Any]] = {}

    def _metric(self, name: str, value: float, meta: dict[str, Any]) -> None:
        if self.storage is not None:
            self.storage.metric(name, value, meta)

    def record_estimate(self, *, project: str, task_id: str, model: str, agent: str, estimated_input: int,
                        estimated_output: int = 0, strategy: str = "default") -> str:
        run_id = f"TI-{uuid.uuid4().hex[:12]}"
        run = {"run_id": run_id, "project": project, "task_id": task_id, "model": model, "agent": agent,
               "strategy": strategy, "estimated_input": int(estimated_input), "estimated_output": int(estimated_output),
               "estimated_total": int(estimated_input) + int(estimated_output), "actual_total": None, "at": _agora()}
        self.runs[run_id] = run
        self._metric("token_usage_estimated", run["estimated_total"], self._meta(run))
        return run_id

    @staticmethod
    def _meta(run: Mapping[str, Any]) -> dict[str, Any]:
        return {k: run.get(k) for k in ("run_id", "project", "task_id", "model", "agent", "strategy")}

    def record_actual(self, run_id: str, *, actual_input: int, actual_output: int = 0,
                      quality: float | None = None) -> dict[str, Any]:
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(f"execução {run_id} sem estimativa prévia")
        if run["actual_total"] is not None:
            raise ValueError(f"execução {run_id} já tem consumo real registrado")
        run.update(actual_input=int(actual_input), actual_output=int(actual_output),
                   actual_total=int(actual_input) + int(actual_output), quality=quality)
        run["delta_input"] = run["actual_input"] - run["estimated_input"]
        run["delta_output"] = run["actual_output"] - run["estimated_output"]
        run["delta_total"] = run["actual_total"] - run["estimated_total"]
        run["error_pct_total"] = (abs(run["delta_total"]) / run["estimated_total"] * 100) if run["estimated_total"] else None
        meta = self._meta(run)
        self._metric("token_usage_actual", run["actual_total"], meta)
        self._metric("token_estimate_delta", run["delta_total"],
                     {**meta, "delta_input": run["delta_input"], "delta_output": run["delta_output"],
                      "error_pct": run["error_pct_total"]})
        return dict(run)

    def summary(self, by: str = "task") -> dict[str, dict[str, Any]]:
        campo = self.GROUPS[by]
        saida: dict[str, dict[str, Any]] = {}
        for run in self.runs.values():
            g = saida.setdefault(str(run[campo]), {"runs": 0, "pending": 0, "estimated_total": 0, "actual_total": 0,
                                                    "delta_total": 0, "quality": []})
            g["runs"] += 1
            if run["actual_total"] is None:
                g["pending"] += 1
                continue
            g["estimated_total"] += run["estimated_total"]
            g["actual_total"] += run["actual_total"]
            g["delta_total"] += run["delta_total"]
            if run.get("quality") is not None:
                g["quality"].append(run["quality"])
        for g in saida.values():
            q = g.pop("quality")
            g["avg_quality"] = sum(q) / len(q) if q else None
        return saida


# ---------------------------------------------------------------- skills sob demanda
class SkillCatalog:
    """Índice barato de skills; o corpo só é carregado quando a tarefa pede."""

    def __init__(self, estimator: TokenEstimator | None = None):
        self.estimator = estimator or TokenEstimator()
        self._skills: dict[str, dict[str, Any]] = {}
        self._bodies: dict[str, str] = {}

    def register(self, name: str, summary: str, loader: Callable[[], str], triggers: Iterable[str] = ()) -> None:
        self._skills[name] = {"name": name, "summary": summary, "loader": loader,
                              "triggers": tuple(t.casefold() for t in triggers)}
        self._bodies.pop(name, None)

    def index(self) -> list[dict[str, Any]]:
        return [{"name": s["name"], "summary": s["summary"], "triggers": list(s["triggers"]),
                 "loaded": s["name"] in self._bodies} for s in self._skills.values()]

    def select(self, goal: str) -> list[str]:
        palavras = set(_normalizar(goal).replace(",", " ").replace(".", " ").split())
        return [s["name"] for s in self._skills.values() if any(t in palavras for t in s["triggers"])]

    def load(self, name: str) -> str:
        if name not in self._skills:
            raise KeyError(f"skill desconhecida: {name}")
        if name not in self._bodies:
            self._bodies[name] = str(self._skills[name]["loader"]())
        return self._bodies[name]

    def invalidate(self, name: str) -> None:
        self._bodies.pop(name, None)

    def loaded(self) -> list[str]:
        return list(self._bodies)

    def tokens_loaded(self) -> int:
        return sum(self.estimator.estimate(b) for b in self._bodies.values())
