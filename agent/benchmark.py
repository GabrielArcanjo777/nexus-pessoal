"""Benchmark de recuperação — relevância e latência medidas, não supostas.

A ADR-005 decidiu **não** adotar banco vetorial nem embeddings neurais antes de
um benchmark, com a busca atual como linha de base. Este módulo é esse
benchmark. Ele existe para que a decisão seja tomada com número, e para que
qualquer mudança futura na recuperação possa ser comparada com o que havia antes.

Métricas, todas padrão e calculadas aqui mesmo, sem dependência:

- **precision@k** — dos k devolvidos, quantos eram relevantes.
- **recall@k** — dos relevantes que existiam, quantos apareceram nos k.
- **MRR** — recíproco da posição do primeiro acerto; pune ranking ruim.
- **latência** p50 e p95, em milissegundos.

Um conjunto de consultas é um JSON com `{"queries": [{"query": ..., "relevant":
[ids], "project": ...}]}`. Sem `relevant`, não há como medir: a consulta é
ignorada e reportada como tal, em vez de inflar o resultado.
"""
from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass(slots=True)
class Query:
    query: str
    relevant: list[str] = field(default_factory=list)
    project: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Query":
        return cls(query=data["query"], relevant=list(data.get("relevant") or []),
                   project=data.get("project"))


def load_queryset(path: str | Path) -> list[Query]:
    dados = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Query.from_dict(q) for q in dados["queries"]]


def _precision_recall(devolvidos: list[str], relevantes: set[str], k: int) -> tuple[float, float]:
    topo = devolvidos[:k]
    if not topo:
        return 0.0, 0.0
    acertos = sum(1 for item in topo if item in relevantes)
    return acertos / len(topo), (acertos / len(relevantes) if relevantes else 0.0)


def _reciprocal_rank(devolvidos: list[str], relevantes: set[str]) -> float:
    for posicao, item in enumerate(devolvidos, start=1):
        if item in relevantes:
            return 1.0 / posicao
    return 0.0


def run(search: Callable[[Query], list[str]], queries: list[Query], k: int = 5,
        label: str = "baseline") -> dict[str, Any]:
    """Roda o conjunto e devolve o relatório. `search` devolve ids ordenados."""
    medidos: list[dict[str, Any]] = []
    ignorados: list[str] = []
    latencias: list[float] = []

    for consulta in queries:
        if not consulta.relevant:
            ignorados.append(consulta.query)
            continue
        inicio = time.perf_counter()
        devolvidos = search(consulta)
        latencias.append((time.perf_counter() - inicio) * 1000)
        relevantes = set(consulta.relevant)
        precisao, revocacao = _precision_recall(devolvidos, relevantes, k)
        medidos.append({"query": consulta.query, "precision": precisao, "recall": revocacao,
                        "rr": _reciprocal_rank(devolvidos, relevantes),
                        "returned": len(devolvidos), "hits": [d for d in devolvidos[:k] if d in relevantes]})

    def media(nome: str) -> float:
        return round(statistics.fmean(m[nome] for m in medidos), 4) if medidos else 0.0

    latencias_ordenadas = sorted(latencias)
    def percentil(p: float) -> float:
        if not latencias_ordenadas:
            return 0.0
        indice = min(len(latencias_ordenadas) - 1, int(round(p * (len(latencias_ordenadas) - 1))))
        return round(latencias_ordenadas[indice], 2)

    return {
        "label": label, "k": k, "queries_measured": len(medidos), "queries_ignored": ignorados,
        f"precision@{k}": media("precision"), f"recall@{k}": media("recall"), "mrr": media("rr"),
        "latency_ms": {"p50": percentil(0.50), "p95": percentil(0.95),
                       "mean": round(statistics.fmean(latencias), 2) if latencias else 0.0},
        "per_query": medidos,
        "note": ("Amostra pequena: trate como indicação, não como medida."
                 if len(medidos) < 10 else ""),
    }


def compare(reports: list[dict[str, Any]], k: int = 5) -> dict[str, Any]:
    """Compara variantes e diz, em uma linha, se a diferença justifica mudar."""
    if len(reports) < 2:
        raise ValueError("compare exige ao menos dois relatórios")
    base, *restantes = reports
    chave = f"precision@{k}"
    linhas = []
    for relatorio in restantes:
        delta_precisao = relatorio[chave] - base[chave]
        delta_mrr = relatorio["mrr"] - base["mrr"]
        delta_latencia = relatorio["latency_ms"]["p95"] - base["latency_ms"]["p95"]
        linhas.append({"label": relatorio["label"], f"delta_{chave}": round(delta_precisao, 4),
                       "delta_mrr": round(delta_mrr, 4), "delta_latency_p95_ms": round(delta_latencia, 2)})
    melhor = max(linhas, key=lambda l: (l[f"delta_{chave}"], l["delta_mrr"]))
    justifica = melhor[f"delta_{chave}"] > 0.05 or melhor["delta_mrr"] > 0.05
    return {"baseline": base["label"], "variants": linhas, "k": k,
            "verdict": ("mudança justificada pela medida" if justifica
                        else "diferença não justifica trocar a implementação atual"),
            "criterion": "ganho > 0.05 em precision@k ou em MRR"}


__all__ = ["Query", "load_queryset", "run", "compare"]
