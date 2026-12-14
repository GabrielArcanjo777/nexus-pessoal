from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import Entity
    from .storage import Storage


class EmbeddingProvider(ABC):
    @abstractmethod
    def embed(self, text: str) -> list[float]: ...


class HashEmbedding(EmbeddingProvider):
    """Optional local baseline for evaluation, not enabled by the Context Compiler."""

    def __init__(self, dimensions: int = 128):
        self.dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in re.findall(r"\w+", text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            vector[index] += -1.0 if digest[4] & 1 else 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    @staticmethod
    def similarity(left: list[float], right: list[float]) -> float:
        return sum(a * b for a, b in zip(left, right))


class OptionalSemanticIndex:
    def __init__(self, provider: EmbeddingProvider | None = None):
        self.provider = provider
        self.items: dict[str, tuple[str, list[float]]] = {}

    @property
    def enabled(self) -> bool:
        return self.provider is not None

    def add(self, item_id: str, text: str) -> None:
        if not self.provider:
            raise RuntimeError("Embeddings não habilitados")
        self.items[item_id] = (text, self.provider.embed(text))

    def search(self, query: str, limit: int = 5) -> list[tuple[str, float]]:
        if not self.provider:
            return []
        target = self.provider.embed(query)
        return sorted(((item_id, HashEmbedding.similarity(target, vector)) for item_id, (_, vector) in self.items.items()), key=lambda item: item[1], reverse=True)[:limit]


# --------------------------------------------------------------------------- local semantics

def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(char for char in text if not unicodedata.combining(char))


STOPWORDS = set("""a o as os um uma uns umas de do da dos das em no na nos nas por para pra com sem que e ou se ao aos
the of and or to in on for with is are be this that it as at by from an não nao mais muito ja já foi ser ter tem
como quando onde qual quais seu sua seus suas ele ela eles elas isso esse essa este esta entre sobre ate até""".split())

# Concept groups give the local embedding a small bilingual / synonym vocabulary.
# It is intentionally short and auditable; it can be replaced by a neural provider.
CONCEPTS = {
    "deploy": "deploy deployment publicar publicacao publicado release producao prod ar subir lancar",
    "database": "banco database sqlite db dados tabela migracao migration schema",
    "test": "teste testes test tests pytest unittest verificacao verificar validar validacao suite qa",
    "secret": "segredo segredos secret credencial credenciais token tokens senha password chave apikey oauth",
    "channel": "canal canais channel channels youtube shorts tiktok instagram",
    "video": "video videos render renderizar renderizacao blender cena cenas narracao voz",
    "decision": "decisao decisoes decidido decidiu decision decided escolha escolhido optou aprovado",
    "requirement": "requisito requisitos requirement requirements criterio criterios aceite entregavel deve precisa",
    "approval": "aprovacao aprovar approval approve hitl humano supervisao confirmacao autorizacao autorizar",
    "bug": "bug bugs erro erros falha falhas defeito problema quebrado crash exception",
    "memory": "memoria memory contexto context historico lembrar continuidade",
    "security": "seguranca security idor rbac permissao permissoes ataque golpe golpes scam fraude",
    "backup": "backup backups restaurar restore recuperacao copia",
    "cost": "custo custos credito creditos gasto preco pago paga billing",
    "auth": "login autenticacao auth captcha 2fa relogin sessao cookie",
    "affiliate": "afiliado afiliados shopee oferta ofertas produto produtos link",
    "academic": "faculdade infnet professor tp1 tp2 disciplina trabalho academico estagio curso",
    "pending": "pendente pendencia pendencias falta faltando todo aguardando bloqueado proximo",
    "done": "feito feita concluido concluida pronto done entregue finalizado implementado",
}
_CONCEPT_INDEX = {word: concept for concept, words in CONCEPTS.items() for word in words.split()}


def tokens(text: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", fold(text)) if token not in STOPWORDS and len(token) > 1]


class LocalSemanticEmbedding(EmbeddingProvider):
    """Dependency-free embedding: words + light stemming + char trigrams + concept ids.

    It captures morphology (decidiu/decisão), accents, typos and a small synonym map. It is not
    a neural model; `HybridRetriever` accepts any other EmbeddingProvider with the same interface.
    """

    def __init__(self, dimensions: int = 512):
        self.dimensions = dimensions

    def _features(self, text: str) -> dict[str, float]:
        features: dict[str, float] = {}
        for token in tokens(text):
            stem = token[:6]
            features["w:" + stem] = features.get("w:" + stem, 0.0) + 1.0
            padded = f"#{token}#"
            for index in range(len(padded) - 2):
                gram = "c:" + padded[index:index + 3]
                features[gram] = features.get(gram, 0.0) + 0.25
            concept = _CONCEPT_INDEX.get(token) or _CONCEPT_INDEX.get(stem)
            if concept is None:
                concept = next((value for key, value in _CONCEPT_INDEX.items() if len(key) >= 5 and token.startswith(key[:5])), None)
            if concept:
                features["k:" + concept] = features.get("k:" + concept, 0.0) + 1.5
        return features

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for feature, weight in self._features(text).items():
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            vector[index] += weight if digest[4] & 1 else -weight
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [round(value / norm, 5) for value in vector]

    @staticmethod
    def similarity(left: list[float], right: list[float]) -> float:
        return sum(a * b for a, b in zip(left, right))

    def expand_query(self, query: str) -> list[str]:
        words = tokens(query)
        expanded = list(words)
        for word in words:
            concept = _CONCEPT_INDEX.get(word) or _CONCEPT_INDEX.get(word[:6])
            if concept:
                expanded.extend(CONCEPTS[concept].split()[:4])
        return list(dict.fromkeys(expanded))


# --------------------------------------------------------------------------- hybrid retrieval

RELIABILITY_WEIGHT = {
    "confirmed": 1.0, "confirmado": 1.0,
    "nao-classificado": 0.85, "unspecified": 0.85,
    "inferred": 0.8, "inferido": 0.8,
    "pending": 0.75, "pendente": 0.75,
    "historical": 0.6, "historico": 0.6,
    "outdated": 0.3, "desatualizado": 0.3,
}
STALE_STATUSES = {"superseded", "orphaned", "outdated", "deleted", "rejected"}


def project_scope(project: str) -> str:
    return f"aop/{project}"


def in_project(entity: "Entity", project: str) -> bool:
    scope = project_scope(project)
    return entity.scope == scope or entity.scope.startswith(scope + "/")


def entity_date(entity: "Entity") -> datetime:
    raw = entity.metadata.get("source_date") or entity.updated_at
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        try:
            value = datetime.fromisoformat(str(entity.updated_at))
        except ValueError:
            return datetime.now(UTC)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@dataclass(slots=True)
class Hit:
    entity: "Entity"
    score: float
    lexical: float = 0.0
    semantic: float = 0.0
    signals: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.entity.id, "kind": self.entity.kind, "title": self.entity.title, "scope": self.entity.scope,
                "status": self.entity.status, "score": round(self.score, 4), "lexical": round(self.lexical, 4),
                "semantic": round(self.semantic, 4), "reliability": self.entity.metadata.get("reliability", "nao-classificado"),
                "source": self.entity.metadata.get("source_file") or self.entity.metadata.get("source_ref"), **self.signals}


class HybridRetriever:
    """Text (FTS5/BM25) + local semantic vectors + recency/reliability/staleness controls.

    Isolation: with `project` set, only entities whose scope is `aop/<project>` (or a child scope
    such as a task) are candidates; `include_global` adds the cross-project `global` scope.
    """

    def __init__(self, storage: "Storage", embedder: EmbeddingProvider | None = None, lexical_weight: float = 0.5, semantic_weight: float = 0.5, half_life_days: float = 60.0):
        self.storage = storage
        self.embedder = embedder or LocalSemanticEmbedding()
        self.lexical_weight = lexical_weight
        self.semantic_weight = semantic_weight
        self.half_life_days = half_life_days

    def candidates(self, project: str | None, include_global: bool, kinds: set[str] | None, include_stale: bool) -> list["Entity"]:
        if project:
            entities = self.storage.list(scope_prefix=project_scope(project))
            if include_global:
                entities += self.storage.list(scope="global")
        else:
            entities = self.storage.list()
        output = []
        for entity in entities:
            # Project registry records are administrative data, not project memory.
            # Never let another project's global registry entry enter an agent context.
            if entity.kind == "project":
                continue
            if kinds and entity.kind not in kinds:
                continue
            if not include_stale and (entity.status in STALE_STATUSES or entity.metadata.get("reliability") in {"outdated", "desatualizado"}):
                continue
            if entity.metadata.get("review") in {"rejected", "quarantined"}:
                continue
            output.append(entity)
        return output

    def _vector(self, entity: "Entity", persist: bool = True) -> list[float]:
        """Vetor da entidade, do cache quando válido. ``persist=False`` não grava o
        cache: uma leitura (GET do painel) não pode escrever no banco."""
        text = f"{entity.title}\n{entity.body}\n{' '.join(entity.tags)}"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        row = self.storage.vector_get(entity.id)
        if row and row["content_hash"] == digest:
            return json.loads(row["vector"])
        vector = self.embedder.embed(text)
        if not persist:
            return vector
        self.storage.vector_put(entity.id, digest, json.dumps(vector))
        return vector

    def _fts_query(self, query: str) -> str:
        words = self.embedder.expand_query(query) if isinstance(self.embedder, LocalSemanticEmbedding) else tokens(query)
        parts = [f'"{word}"*' if len(word) >= 4 else f'"{word}"' for word in words[:24]]
        return " OR ".join(parts)

    def search(self, query: str, project: str | None = None, include_global: bool = True, kinds: set[str] | list[str] | None = None,
               limit: int = 10, include_stale: bool = False, min_score: float = 0.05,
               persist_vectors: bool = True) -> list[Hit]:
        kind_set = set(kinds) if kinds else None
        candidates = {entity.id: entity for entity in self.candidates(project, include_global, kind_set, include_stale)}
        if not candidates:
            return []
        lexical_raw = {entity_id: score for entity_id, score in self.storage.fts(self._fts_query(query), limit=1000) if entity_id in candidates}
        top_lexical = max(lexical_raw.values(), default=0.0) or 1.0
        query_vector = self.embedder.embed(query)
        now = datetime.now(UTC)
        hits = []
        for entity_id, entity in candidates.items():
            lexical = max(0.0, lexical_raw.get(entity_id, 0.0) / top_lexical)
            semantic = max(0.0, LocalSemanticEmbedding.similarity(query_vector, self._vector(entity, persist=persist_vectors)))
            base = self.lexical_weight * lexical + self.semantic_weight * semantic
            if base <= 0:
                continue
            age_days = max(0.0, (now - entity_date(entity)).total_seconds() / 86400)
            recency = 0.5 ** (age_days / self.half_life_days)
            reliability = RELIABILITY_WEIGHT.get(str(entity.metadata.get("reliability", "nao-classificado")), 0.85)
            # Recent decisions win over older ones on the same subject; other kinds get a mild boost.
            recency_factor = (0.7 + 0.3 * recency) if entity.kind == "decision" else (0.9 + 0.1 * recency)
            stale_factor = 0.5 if entity.status in STALE_STATUSES else 1.0
            score = base * reliability * recency_factor * stale_factor
            if score >= min_score:
                hits.append(Hit(entity, score, lexical, semantic, {"recency": round(recency, 3)}))
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]
