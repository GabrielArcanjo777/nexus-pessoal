from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..aop import _plain, _slug
from ..retrieval import fold


@dataclass(slots=True)
class Candidate:
    """One unit of knowledge proposed by an importer. Nothing is consolidated until a human approves it."""

    source_type: str
    source_ref: str
    title: str
    body: str
    kind: str = "fact"          # fact | decision | requirement | task | state | preference
    project: str | None = None
    source_date: str | None = None
    reliability: str = "historical"
    confidence: float = 0.6
    status_hint: str | None = None  # done | pending
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        normal = re.sub(r"\s+", " ", fold(f"{self.kind}|{self.project}|{self.body}")).strip()
        return hashlib.sha256(normal.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "content_hash": self.content_hash}


# ----------------------------------------------------------------------------- signals

SIGNALS = {
    "decision": r"\b(decid\w*|decisao|decisoes|aprovad[oa]s?|escolh\w+|optamos|optou|vamos usar|ficou definido|definid[oa] que|regra:|padrao (?:e|agora)|why:|por que:|motivo:)",
    "requirement": r"\b(deve(?:m)?|precisa(?:m)?|obrigatori\w+|nao pode|nunca|sempre|criterio\w*|requisito\w*|exig\w+|must|should|never|always|proibid\w+)\b",
    "done": r"(\b(feit[oa]|concluid[oa]|no ar|implementad[oa]|finalizad[oa]|entregue|pronto|resolvid[oa]|done|merged?|aplicad[oa]|validad[oa])\b|✅)",
    "pending": r"\b(pendente\w*|pendencia\w*|falta(?:m)?|todo|a fazer|sem deploy|bloquead[oa]|aguardando|proxima acao|next|retomar|nao testad[oa]|ainda nao)\b",
}
_COMPILED = {name: re.compile(pattern) for name, pattern in SIGNALS.items()}


def signals(text: str) -> set[str]:
    folded = fold(text)
    return {name for name, pattern in _COMPILED.items() if pattern.search(folded)}


def classify(text: str, default_kind: str = "fact") -> tuple[str, str | None]:
    found = signals(text)
    status = "done" if "done" in found else ("pending" if "pending" in found else None)
    if "decision" in found:
        return "decision", status
    if status == "pending":
        return "task", status
    if "requirement" in found:
        return "requirement", status
    if status == "done":
        return "state", status
    return default_kind, status


def reliability_for(text: str, default: str = "historical") -> str:
    folded = fold(text)
    if re.search(r"\b(nao confirmad\w*|hipotet\w*|hipotese|recomend\w+|sugest\w+|proposta|talvez|provavelmente|nao validad\w*)", folded):
        return "inferred"
    if re.search(r"\b(pendente de confirmacao|a confirmar|confirmar com)", folded):
        return "pending"
    return default


def age_days(date: str | None) -> float | None:
    if not date:
        return None
    try:
        value = datetime.fromisoformat(date.replace("Z", "+00:00"))
    except ValueError:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=UTC)
    return (datetime.now(UTC) - value).total_seconds() / 86400


def iso(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10**11 else value
        return datetime.fromtimestamp(seconds, UTC).isoformat()
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.isoformat()
    except ValueError:
        match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
        if match:
            return f"{match.group(3)}-{int(match.group(2)):02d}-{int(match.group(1)):02d}"
        return None


# ----------------------------------------------------------------------------- projects

class ProjectResolver:
    """Maps a path, folder name or free text to a project slug using the vault registry."""

    def __init__(self, registry: list[dict[str, Any]]):
        self.registry = registry
        self.keywords: dict[str, set[str]] = {}
        for item in registry:
            words = {item["slug"], *(_slug(alias) for alias in item.get("aliases") or [])}
            self.keywords[item["slug"]] = {word for word in words if len(word) >= 4}

    def from_path(self, path: str | None) -> str | None:
        if not path:
            return None
        text = str(path).replace("\\", "/").casefold().rstrip("/")
        best = None
        for item in self.registry:
            for raw in item.get("paths") or []:
                candidate = str(raw).replace("\\", "/").casefold().rstrip("/")
                if text == candidate or text.startswith(candidate + "/"):
                    if best is None or len(candidate) > best[0]:
                        best = (len(candidate), item["slug"])
        if best:
            return best[1]
        slug_text = _slug(text)
        for slug, words in self.keywords.items():
            if any(word in slug_text for word in words if len(word) >= 6):
                return slug
        return None

    def from_text(self, *texts: str, minimum: int = 2) -> str | None:
        joined = _slug(" ".join(text or "" for text in texts))
        padded = f"-{joined}-"
        scores = {}
        for slug, words in self.keywords.items():
            score = sum(padded.count(f"-{word}-") * (2 if word == slug else 1) for word in words)
            if score:
                scores[slug] = score
        if not scores:
            return None
        slug, score = max(scores.items(), key=lambda item: item[1])
        return slug if score >= minimum else None

    def resolve(self, path: str | None = None, *texts: str) -> str | None:
        return self.from_path(path) or self.from_text(*texts)


def plain(value: str) -> str:
    return _plain(value)
