"""Model Registry do NEXUS (plano v1.2, seção 3.12).

Catálogo de modelos carregado de arquivo. Nenhum modelo fica fixo no código.

Regras:
- Todo campo ausente, nulo, inválido ou não conferido vale ``UNKNOWN``
  ("desconhecido"). Nunca vira 0, "" nem um palpite.
- Dado verificado há mais de ``STALE_AFTER_DAYS`` dias é sinalizado como antigo.
- Modelo sem fonte, sem data de verificação conhecida, antigo ou não confirmado
  como disponível não é recomendado. Descobrir um modelo não o libera para uso.

Este módulo não faz chamada de rede, não fala com provedores e não grava nada.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

UNKNOWN = "desconhecido"
STALE_AFTER_DAYS = 90
AVAILABLE = "disponivel"

FRESH = "atual"
STALE = "antiga"
UNVERIFIED = "desconhecida"

#: Catálogo distribuído com o projeto. Começa vazio: entradas reais exigem fonte e data.
DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "model_catalog.json"


class CatalogError(ValueError):
    """Arquivo de catálogo malformado. Entradas individuais ruins não levantam isto."""


# --------------------------------------------------------------- normalização
def _text(value: Any) -> Any:
    return value.strip() if isinstance(value, str) and value.strip() else UNKNOWN


def _flag(value: Any) -> Any:
    return value if isinstance(value, bool) else UNKNOWN


def _positive_int(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return UNKNOWN
    return value


def _non_negative_number(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return UNKNOWN
    return value


def _text_list(value: Any) -> Any:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        return UNKNOWN
    return [item.strip() for item in value]


def _verified_date(value: Any, today: date) -> Any:
    if not isinstance(value, str) or not value.strip():
        return UNKNOWN
    try:
        parsed = datetime.fromisoformat(value.strip()).date()
    except ValueError:
        return UNKNOWN
    return UNKNOWN if parsed > today else parsed  # data futura não é verificação válida


def _pricing(value: Any) -> dict[str, Any]:
    raw = value if isinstance(value, dict) else {}
    return {
        "input_per_mtok": _non_negative_number(raw.get("input_per_mtok")),
        "output_per_mtok": _non_negative_number(raw.get("output_per_mtok")),
        "currency": _text(raw.get("currency")),
    }


# ------------------------------------------------------------------- modelo
@dataclass(slots=True)
class ModelEntry:
    provider: Any
    model_id: str
    context_window: Any = UNKNOWN
    #: capacidades declaradas pela fonte (ex.: coding, reasoning); desconhecido se ausente.
    capabilities: Any = UNKNOWN
    tools: Any = UNKNOWN
    streaming: Any = UNKNOWN
    multimodal: Any = UNKNOWN
    pricing: dict[str, Any] = field(default_factory=lambda: _pricing(None))
    limitations: Any = UNKNOWN
    availability: Any = UNKNOWN
    source: Any = UNKNOWN
    verified_at: Any = UNKNOWN

    def freshness(self, now: datetime | None = None) -> str:
        """``atual``, ``antiga`` ou ``desconhecida`` (sem data de verificação válida)."""
        if not isinstance(self.verified_at, date):
            return UNVERIFIED
        age_days = (_today(now) - self.verified_at).days
        return STALE if age_days > STALE_AFTER_DAYS else FRESH

    def recommendation(self, now: datetime | None = None) -> tuple[bool, list[str]]:
        """Devolve (recomendável, motivos para não recomendar)."""
        reasons: list[str] = []
        if self.provider == UNKNOWN:
            reasons.append("provedor desconhecido")
        if self.source == UNKNOWN:
            reasons.append("sem fonte")
        freshness = self.freshness(now)
        if freshness == UNVERIFIED:
            reasons.append("data de verificação desconhecida")
        elif freshness == STALE:
            reasons.append(f"dado antigo (mais de {STALE_AFTER_DAYS} dias)")
        if self.availability != AVAILABLE:
            reasons.append("disponibilidade não confirmada")
        return (not reasons, reasons)

    def to_dict(self, now: datetime | None = None) -> dict[str, Any]:
        recommended, reasons = self.recommendation(now)
        return {
            "provider": self.provider,
            "model_id": self.model_id,
            "context_window": self.context_window,
            "capabilities": self.capabilities,
            "tools": self.tools,
            "streaming": self.streaming,
            "multimodal": self.multimodal,
            "pricing": dict(self.pricing),
            "limitations": self.limitations,
            "availability": self.availability,
            "source": self.source,
            "verified_at": self.verified_at.isoformat() if isinstance(self.verified_at, date) else UNKNOWN,
            "freshness": self.freshness(now),
            "recommendable": recommended,
            "recommendation_blockers": reasons,
        }


def _today(now: datetime | None) -> date:
    moment = now if now is not None else datetime.now(timezone.utc)
    return moment.date()


def parse_entry(raw: dict[str, Any], now: datetime | None = None) -> ModelEntry:
    """Converte um item do arquivo. Levanta ``ValueError`` só se a identidade faltar."""
    model_id = raw.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model_id ausente ou vazio")
    return ModelEntry(
        provider=_text(raw.get("provider")),
        model_id=model_id.strip(),
        context_window=_positive_int(raw.get("context_window")),
        capabilities=_text_list(raw.get("capabilities")),
        tools=_flag(raw.get("tools")),
        streaming=_flag(raw.get("streaming")),
        multimodal=_text_list(raw.get("multimodal")),
        pricing=_pricing(raw.get("pricing")),
        limitations=_text_list(raw.get("limitations")),
        availability=_text(raw.get("availability")),
        source=_text(raw.get("source")),
        verified_at=_verified_date(raw.get("verified_at"), _today(now)),
    )


# ------------------------------------------------------------------ catálogo
@dataclass(slots=True)
class Catalog:
    entries: list[ModelEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def get(self, provider: str, model_id: str) -> ModelEntry | None:
        for entry in self.entries:
            if entry.provider == provider and entry.model_id == model_id:
                return entry
        return None

    def recommendable(self, now: datetime | None = None) -> list[ModelEntry]:
        return [entry for entry in self.entries if entry.recommendation(now)[0]]


def parse_catalog(data: Any, now: datetime | None = None) -> Catalog:
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise CatalogError('o catálogo precisa de um objeto com a lista "models"')
    catalog = Catalog()
    seen: set[tuple[Any, str]] = set()
    for index, raw in enumerate(data["models"]):
        if not isinstance(raw, dict):
            catalog.errors.append(f"item {index}: não é um objeto")
            continue
        try:
            entry = parse_entry(raw, now)
        except ValueError as exc:
            catalog.errors.append(f"item {index}: {exc}")
            continue
        key = (entry.provider, entry.model_id)
        if key in seen:
            catalog.errors.append(f"item {index}: duplicado de {entry.provider}/{entry.model_id}, ignorado")
            continue
        seen.add(key)
        catalog.entries.append(entry)
    return catalog


def load_catalog(path: str | Path = DEFAULT_CATALOG_PATH, now: datetime | None = None) -> Catalog:
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogError(f"não foi possível ler {file_path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"JSON inválido em {file_path}: {exc}") from exc
    return parse_catalog(data, now)
