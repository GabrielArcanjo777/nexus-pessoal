"""Ponte entre o catálogo de modelos (`model_registry`) e o Smart Model Router.

Os dois módulos foram escritos em paralelo, cada um com o seu vocabulário: o
catálogo usa ``availability``, ``pricing`` e o marcador ``"desconhecido"``; o
router espera ``available``, preços soltos e ``None``. Ligados diretamente, todo
modelo real ficava invisível ao router. Esta ponte é o único lugar que conhece os
dois lados, para que nenhum deles precise importar o outro.

Regras que a ponte preserva:

- Só chega ao router o que o próprio catálogo considera recomendável (fonte,
  data recente e disponibilidade confirmada). O resto fica em ``excluded()``,
  com o motivo dado pelo catálogo.
- Desconhecido continua desconhecido: ``"desconhecido"`` vira ``None``, nunca ``0``.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterator

from .model_registry import UNKNOWN, Catalog, ModelEntry


def _known(value: Any) -> Any:
    return None if value == UNKNOWN else value


def _capabilities(entry: ModelEntry) -> frozenset[str] | None:
    """Capacidades declaradas; ``tools`` e ``multimodal`` entram só se confirmados."""
    declared = _known(entry.capabilities)
    if declared is None:
        return None  # sem lista declarada, o router não pode presumir nada
    caps = set(declared)
    if entry.tools is True:
        caps.add("tools")
    if isinstance(entry.multimodal, list) and entry.multimodal:
        caps.add("multimodal")
    return frozenset(caps)


def to_router_entry(entry: ModelEntry) -> dict[str, Any]:
    pricing = entry.pricing or {}
    verified = entry.verified_at.isoformat() if isinstance(entry.verified_at, date) else None
    return {
        "model_id": entry.model_id,
        "provider": _known(entry.provider),
        # Chamado só para entradas recomendáveis: disponibilidade já confirmada pelo catálogo.
        "available": True,
        "capabilities": _capabilities(entry),
        "capability_levels": None,
        "context_window": _known(entry.context_window),
        "input_price_per_million": _known(pricing.get("input_per_mtok", UNKNOWN)),
        "output_price_per_million": _known(pricing.get("output_per_mtok", UNKNOWN)),
        "currency": _known(pricing.get("currency", UNKNOWN)),
        "reliability": None,
        "typical_latency_s": None,
        "source": _known(entry.source),
        "verified_at": verified,
    }


class RegistryCatalog:
    """Implementa o `ModelCatalog` que o router espera, a partir do catálogo real."""

    def __init__(self, catalog: Catalog, now: datetime | None = None):
        self.catalog = catalog
        self.now = now

    def list_models(self) -> Iterator[dict[str, Any]]:
        for entry in self.catalog.entries:
            if entry.recommendation(self.now)[0]:
                yield to_router_entry(entry)

    def excluded(self) -> dict[str, str]:
        """``provedor/modelo`` -> motivos pelos quais o catálogo não o recomenda."""
        result = {}
        for entry in self.catalog.entries:
            ok, reasons = entry.recommendation(self.now)
            if not ok:
                result[f"{_known(entry.provider) or UNKNOWN}/{entry.model_id}"] = "; ".join(reasons)
        return result


__all__ = ["RegistryCatalog", "to_router_entry"]
