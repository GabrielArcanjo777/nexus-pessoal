"""Adaptive Learning do NEXUS — etapa 5B.7 (§3.12 do plano mestre, item 12 da §16).

O NEXUS aprende com os resultados reais dos projetos do usuário, em vez de
recomendar pelo modelo mais famoso. O risco a evitar é transformar pouca
evidência em falsa certeza. Por isso este módulo é deliberadamente conservador:

* Abaixo de uma amostra mínima configurável a resposta é **"sem histórico
  suficiente"** e nenhum modelo é declarado superior.
* Toda estatística carrega a sua **base**: número de execuções, período e
  métodos de avaliação.
* Uma única experiência nunca vira regra (``MIN_SAMPLES_FLOOR``).
* O identificador do modelo é comparado **exatamente**: versão nova, ou grafia
  diferente, é modelo diferente e não herda histórico.
* Preferência do usuário (satisfação), característica do projeto (recorte por
  projeto) e desempenho da ferramenta (avaliação) ficam em blocos separados.
* Entre projetos, só métricas agregadas; nenhum conteúdo, nome de projeto ou id.
* O usuário desliga a coleta, apaga e exporta o histórico.
* Avaliação feita por modelo é **indício**, marcada como tal, e nunca entra
  na taxa de desempenho medida.

Escopo: o módulo não persiste nada. Recebe um backend por injeção
(``HistoryBackend``) e devolve estatísticas. ``InMemoryHistory`` é apenas a
implementação de referência para testes; a persistência real fica para a
integração. O avaliador de resultados (branch feat/outcome-benchmark) não é
importado: ``evaluation_from_outcome`` adapta qualquer objeto que cumpra
``OutcomeLike``.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from typing import Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

INSUFFICIENT = "sem_historico_suficiente"
OK = "ok"

#: Nenhuma configuração pode deixar uma única execução virar regra.
MIN_SAMPLES_FLOOR = 2
DEFAULT_MIN_SAMPLES = 10

EXPORT_FORMAT = "nexus.adaptive_learning.v1"

#: Métodos de avaliação aceitos e a natureza de cada um.
#: "objetiva" e "humana" são medidas; "indicio" é opinião de modelo ou relato
#: que não foi reproduzido aqui (ex.: relatório de testes fornecido pela entrega).
EVALUATION_METHODS: Dict[str, str] = {
    "automated_test": "objetiva",
    "benchmark": "objetiva",
    "static_analysis": "objetiva",
    "reproducible_check": "objetiva",
    "human_review": "humana",
    "user_acceptance": "humana",
    "model_judge": "indicio",
    "external_report": "indicio",
}

#: Nomes usados pela avaliação de resultados (outcome_benchmark) -> nome canônico.
#: "relatorio_externo" NÃO vira teste automatizado: não foi reproduzido aqui.
METHOD_ALIASES: Dict[str, str] = {
    "teste_automatizado": "automated_test",
    "validador": "static_analysis",
    "linter": "static_analysis",
    "comparacao_objetiva": "reproducible_check",
    "revisao_humana": "human_review",
    "relatorio_externo": "external_report",
}

SATISFACTION_RANGE = (1, 5)


# --------------------------------------------------------------------------- #
# Registro de execução
# --------------------------------------------------------------------------- #

def _require_text(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} é obrigatório e não pode ser vazio")


def _non_negative(name: str, value, kind=(int, float)) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, kind) or value < 0:
        raise ValueError(f"{name} deve ser número não negativo ou None (desconhecido)")


def _parse_ts(value: str) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"timestamp inválido: {value!r}") from exc
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Evaluation:
    """Resultado da avaliação de uma execução e o método que o produziu."""

    method: str
    score: Optional[float]
    passed: Optional[bool]
    evaluator: str

    def __post_init__(self) -> None:
        if self.method in METHOD_ALIASES:
            object.__setattr__(self, "method", METHOD_ALIASES[self.method])
        if self.method not in EVALUATION_METHODS:
            raise ValueError(f"método de avaliação desconhecido: {self.method!r}; "
                             f"aceitos: {sorted(EVALUATION_METHODS)}")
        _require_text("evaluator", self.evaluator)
        if self.evaluator.startswith("model:") and self.method != "model_judge":
            raise ValueError("avaliador é um modelo: o método tem de ser 'model_judge' (indício)")
        if self.score is not None:
            if isinstance(self.score, bool) or not isinstance(self.score, (int, float)) \
                    or not 0.0 <= self.score <= 1.0:
                raise ValueError("score deve estar em [0, 1] ou ser None")
        if self.passed is not None and not isinstance(self.passed, bool):
            raise ValueError("passed deve ser bool ou None")

    @property
    def kind(self) -> str:
        return EVALUATION_METHODS[self.method]

    @property
    def is_measurement(self) -> bool:
        """Falso para avaliação por modelo ou relato não reproduzido: é indício, não medida."""
        return self.kind != "indicio"


class OutcomeLike(Protocol):
    """Interface esperada do avaliador de resultados (feat/outcome-benchmark)."""

    method: str
    score: Optional[float]
    passed: Optional[bool]
    evaluator: str


def evaluation_from_outcome(outcome: OutcomeLike) -> Evaluation:
    """Adapta o resultado do avaliador externo, revalidando tudo aqui."""
    return Evaluation(method=outcome.method, score=outcome.score,
                      passed=outcome.passed, evaluator=outcome.evaluator)


@dataclass(frozen=True)
class ExecutionRecord:
    """Uma execução real. ``None`` significa desconhecido, nunca zero."""

    execution_id: str
    timestamp: str  # ISO-8601
    project_id: str
    model_id: str  # identificador exato; não é normalizado
    task_category: str
    task_domain: str
    complexity: str
    strategy: str
    skills_used: Tuple[str, ...] = ()
    tools_used: Tuple[str, ...] = ()
    effort: Optional[str] = None
    tokens_estimated: Optional[int] = None
    tokens_actual: Optional[int] = None
    duration_seconds: Optional[float] = None
    cost_usd: Optional[float] = None
    evaluation: Optional[Evaluation] = None
    corrections_needed: Tuple[str, ...] = ()
    late_errors: Tuple[str, ...] = ()
    user_satisfaction: Optional[int] = None

    def __post_init__(self) -> None:
        for name in ("execution_id", "project_id", "model_id", "task_category",
                     "task_domain", "complexity", "strategy"):
            _require_text(name, getattr(self, name))
        _parse_ts(self.timestamp)
        _non_negative("tokens_estimated", self.tokens_estimated, int)
        _non_negative("tokens_actual", self.tokens_actual, int)
        _non_negative("duration_seconds", self.duration_seconds)
        _non_negative("cost_usd", self.cost_usd)
        if self.user_satisfaction is not None:
            lo, hi = SATISFACTION_RANGE
            if isinstance(self.user_satisfaction, bool) or not isinstance(self.user_satisfaction, int) \
                    or not lo <= self.user_satisfaction <= hi:
                raise ValueError(f"user_satisfaction deve ser inteiro em [{lo}, {hi}] ou None")
        if self.evaluation is not None and not isinstance(self.evaluation, Evaluation):
            raise ValueError("evaluation deve ser Evaluation ou None")
        for name in ("skills_used", "tools_used", "corrections_needed", "late_errors"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @property
    def when(self) -> datetime:
        return _parse_ts(self.timestamp)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Backend injetado
# --------------------------------------------------------------------------- #

class HistoryBackend(Protocol):
    """Onde os registros vivem. A integração fornece a implementação real."""

    def append(self, record: ExecutionRecord) -> None: ...
    def records(self) -> List[ExecutionRecord]: ...
    def replace(self, record: ExecutionRecord) -> None: ...
    def delete(self, execution_ids: Sequence[str]) -> int: ...


class SQLiteHistoryBackend:
    """Histórico local persistente, separado do conteúdo das conversas.

    Guarda somente metadados de execução e avaliações; não prompts, respostas
    ou credenciais. Cada operação abre sua própria conexão para concorrência.
    """

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def __init__(self, db_path: str | Path) -> None:
        # Construir o backend não toca no banco. Antes o __init__ criava a tabela,
        # e um simples GET /api/status alterava o esquema do workspace aberto —
        # foi assim que o banco histórico ganhou esta tabela fora das migrações.
        self.path = Path(db_path)

    def _ensure_schema(self, db) -> None:
        """Cria a tabela na primeira escrita, e só nela."""
        db.execute("CREATE TABLE IF NOT EXISTS nexus_learning_records (execution_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, project_id TEXT NOT NULL, model_id TEXT NOT NULL, task_category TEXT NOT NULL, record_json TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_nexus_learning_lookup ON nexus_learning_records(task_category, model_id, timestamp)")

    def _has_table(self) -> bool:
        """Leitura sem efeito colateral: não cria arquivo nem tabela."""
        if not self.path.exists():
            return False
        db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nexus_learning_records'").fetchone() is not None
        finally:
            db.close()

    @staticmethod
    def _encode(record: ExecutionRecord) -> str:
        return json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _decode(raw: str) -> ExecutionRecord:
        data = json.loads(raw)
        evaluation = data.get("evaluation")
        if evaluation is not None:
            data["evaluation"] = Evaluation(**evaluation)
        for key in ("skills_used", "tools_used", "corrections_needed", "late_errors"):
            data[key] = tuple(data.get(key) or ())
        return ExecutionRecord(**data)

    def append(self, record: ExecutionRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            self._ensure_schema(db)
            db.execute("INSERT INTO nexus_learning_records (execution_id,timestamp,project_id,model_id,task_category,record_json) VALUES(?,?,?,?,?,?)", (record.execution_id, record.timestamp, record.project_id, record.model_id, record.task_category, self._encode(record)))

    def records(self) -> List[ExecutionRecord]:
        if not self._has_table():
            return []
        with self._connection() as db:
            rows = db.execute("SELECT record_json FROM nexus_learning_records ORDER BY timestamp, execution_id").fetchall()
        return [self._decode(row[0]) for row in rows]

    def replace(self, record: ExecutionRecord) -> None:
        if not self._has_table():
            raise KeyError(f"execução {record.execution_id!r} não encontrada")
        with self._connection() as db:
            cursor = db.execute("UPDATE nexus_learning_records SET timestamp=?,project_id=?,model_id=?,task_category=?,record_json=? WHERE execution_id=?", (record.timestamp, record.project_id, record.model_id, record.task_category, self._encode(record), record.execution_id))
            if cursor.rowcount == 0:
                raise KeyError(f"execução {record.execution_id!r} não encontrada")

    def delete(self, execution_ids: Sequence[str]) -> int:
        ids = tuple(dict.fromkeys(execution_ids))
        if not ids:
            return 0
        if not self._has_table():
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._connection() as db:
            cursor = db.execute(f"DELETE FROM nexus_learning_records WHERE execution_id IN ({placeholders})", ids)
            return cursor.rowcount


class InMemoryHistory:
    """Implementação de referência, só para testes. Não persiste nada."""

    def __init__(self) -> None:
        self._items: List[ExecutionRecord] = []

    def append(self, record: ExecutionRecord) -> None:
        self._items.append(record)

    def records(self) -> List[ExecutionRecord]:
        return list(self._items)

    def replace(self, record: ExecutionRecord) -> None:
        self._items = [record if r.execution_id == record.execution_id else r for r in self._items]

    def delete(self, execution_ids: Sequence[str]) -> int:
        ids = set(execution_ids)
        before = len(self._items)
        self._items = [r for r in self._items if r.execution_id not in ids]
        return before - len(self._items)


# --------------------------------------------------------------------------- #
# Estatísticas — sempre com base
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Base:
    """Sobre o que a estatística foi calculada."""

    runs: int
    period_start: Optional[str]
    period_end: Optional[str]
    evaluation_methods: Tuple[Tuple[str, int], ...]

    @classmethod
    def of(cls, records: Sequence[ExecutionRecord]) -> "Base":
        if not records:
            return cls(0, None, None, ())
        ordered = sorted(records, key=lambda r: r.when)
        methods = Counter(r.evaluation.method if r.evaluation else "sem_avaliacao" for r in records)
        return cls(len(records), ordered[0].timestamp, ordered[-1].timestamp,
                   tuple(sorted(methods.items())))

    def to_dict(self) -> dict:
        return {"runs": self.runs, "period_start": self.period_start,
                "period_end": self.period_end,
                "evaluation_methods": dict(self.evaluation_methods)}


def _mean(values: Iterable[float]) -> Optional[float]:
    vals = list(values)
    return sum(vals) / len(vals) if vals else None


def _insufficient_msg(have: int, need: int, what: str) -> str:
    return (f"sem histórico suficiente: {have} {what}, mínimo {need}. "
            "Nenhuma conclusão é tirada desta base.")


@dataclass(frozen=True)
class PerformanceBlock:
    """Desempenho medido (avaliação objetiva ou humana). Exclui avaliação por modelo."""

    kind: str
    status: str
    base: Base
    #: Sucesso limpo: passou, sem correção necessária e sem erro descoberto depois.
    success_rate: Optional[float]
    mean_score: Optional[float]
    message: str
    #: Fração das execuções medidas que precisaram de correção / tiveram erro tardio.
    correction_rate: Optional[float] = None
    late_error_rate: Optional[float] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["base"] = self.base.to_dict()
        return d


@dataclass(frozen=True)
class IndicativeBlock:
    """Avaliação feita por modelo: indício, nunca medida objetiva."""

    kind: str
    status: str
    base: Base
    mean_score: Optional[float]
    message: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["base"] = self.base.to_dict()
        return d


@dataclass(frozen=True)
class PreferenceBlock:
    """Satisfação declarada pelo usuário. É preferência, não desempenho."""

    kind: str
    status: str
    base: Base
    mean_satisfaction: Optional[float]
    message: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["base"] = self.base.to_dict()
        return d


@dataclass(frozen=True)
class CostBlock:
    """Custo, tokens e tempo. Valores desconhecidos não entram na média."""

    status: str
    base: Base
    known: int
    unknown: int
    mean_usd: Optional[float]
    mean_tokens_estimated: Optional[float]
    mean_tokens_actual: Optional[float]
    mean_duration_seconds: Optional[float]
    message: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["base"] = self.base.to_dict()
        return d


@dataclass(frozen=True)
class CategorySummary:
    kind: str  # "desempenho_geral" ou "caracteristica_projeto"
    task_category: str
    model_id: str
    base: Base
    performance: PerformanceBlock
    model_judged: IndicativeBlock
    user_preference: PreferenceBlock
    cost: CostBlock
    corrections_count: int
    late_errors_count: int
    project_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "task_category": self.task_category,
            "model_id": self.model_id, "project_id": self.project_id,
            "base": self.base.to_dict(),
            "performance": self.performance.to_dict(),
            "model_judged": self.model_judged.to_dict(),
            "user_preference": self.user_preference.to_dict(),
            "cost": self.cost.to_dict(),
            "corrections_count": self.corrections_count,
            "late_errors_count": self.late_errors_count,
        }


@dataclass(frozen=True)
class Comparison:
    task_category: str
    model_a: str
    model_b: str
    status: str
    better: Optional[str]
    base_a: Base
    base_b: Base
    message: str


@dataclass(frozen=True)
class RecordResult:
    accepted: bool
    reason: str = ""


# --------------------------------------------------------------------------- #
# Fachada
# --------------------------------------------------------------------------- #

class AdaptiveLearning:
    def __init__(self, history: HistoryBackend, *, min_samples: int = DEFAULT_MIN_SAMPLES,
                 collection_enabled: bool = True) -> None:
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) \
                or min_samples < MIN_SAMPLES_FLOOR:
            raise ValueError(f"min_samples deve ser inteiro >= {MIN_SAMPLES_FLOOR}: "
                             "uma única experiência nunca vira regra")
        self.history = history
        self.min_samples = min_samples
        self._collection_enabled = bool(collection_enabled)

    # -- controle do usuário ------------------------------------------------ #

    @property
    def collection_enabled(self) -> bool:
        return self._collection_enabled

    def enable_collection(self) -> None:
        self._collection_enabled = True

    def disable_collection(self) -> None:
        self._collection_enabled = False

    def record(self, record: ExecutionRecord) -> RecordResult:
        if not self._collection_enabled:
            return RecordResult(False, "coleta desligada pelo usuário")
        if not isinstance(record, ExecutionRecord):
            return RecordResult(False, "registro inválido")
        if any(r.execution_id == record.execution_id for r in self.history.records()):
            return RecordResult(False, f"execução {record.execution_id!r} já registrada")
        self.history.append(record)
        return RecordResult(True)

    def report_late_error(self, execution_id: str, description: str) -> RecordResult:
        """Anexa um erro descoberto depois da execução."""
        if not self._collection_enabled:
            return RecordResult(False, "coleta desligada pelo usuário")
        _require_text("description", description)
        for r in self.history.records():
            if r.execution_id == execution_id:
                updated = ExecutionRecord(**{**r.__dict__, "late_errors": r.late_errors + (description,)})
                self.history.replace(updated)
                return RecordResult(True)
        return RecordResult(False, f"execução {execution_id!r} não encontrada")

    def forget(self, *, project_id: Optional[str] = None, model_id: Optional[str] = None,
               before: Optional[str] = None) -> int:
        """Apaga de fato. Sem filtro, apaga tudo. Verifica a remoção no backend."""
        limit = _parse_ts(before) if before else None
        targets = [r.execution_id for r in self.history.records()
                   if (project_id is None or r.project_id == project_id)
                   and (model_id is None or r.model_id == model_id)
                   and (limit is None or r.when < limit)]
        if not targets:
            return 0
        self.history.delete(targets)
        remaining = {r.execution_id for r in self.history.records()} & set(targets)
        if remaining:
            raise RuntimeError(f"backend não removeu {len(remaining)} registro(s); "
                               "o histórico NÃO foi apagado")
        return len(targets)

    def export(self) -> dict:
        """Exporta o histórico completo do usuário, conteúdo incluído."""
        return {
            "format": EXPORT_FORMAT,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "collection_enabled": self._collection_enabled,
            "min_samples": self.min_samples,
            "records": [r.to_dict() for r in self.history.records()],
        }

    # -- estatística -------------------------------------------------------- #

    @staticmethod
    def _group(records: Iterable[ExecutionRecord]) -> Dict[Tuple[str, str], List[ExecutionRecord]]:
        groups: Dict[Tuple[str, str], List[ExecutionRecord]] = defaultdict(list)
        for r in records:
            groups[(r.task_category, r.model_id)].append(r)  # identificador exato
        return groups

    def _performance(self, records: Sequence[ExecutionRecord]) -> PerformanceBlock:
        measured = [r for r in records if r.evaluation and r.evaluation.is_measurement]
        base = Base.of(measured)
        if len(measured) < self.min_samples:
            return PerformanceBlock("desempenho_ferramenta", INSUFFICIENT, base, None, None,
                                    _insufficient_msg(len(measured), self.min_samples,
                                                      "execução(ões) com avaliação medida"))
        # Passar no teste e depois precisar de correção, ou quebrar mais tarde, não é sucesso:
        # é retrabalho. Sem isso, o modelo que mais exige correção podia "vencer" a comparação.
        judged = [r for r in measured if r.evaluation.passed is not None]
        clean = [r.evaluation.passed and not r.corrections_needed and not r.late_errors for r in judged]
        scores = [r.evaluation.score for r in measured if r.evaluation.score is not None]
        rate = (sum(clean) / len(clean)) if clean else None
        correction_rate = sum(1 for r in measured if r.corrections_needed) / len(measured)
        late_error_rate = sum(1 for r in measured if r.late_errors) / len(measured)
        message = ("medido por avaliação objetiva ou humana; sucesso só conta sem correção nem erro "
                   "descoberto depois; ver métodos na base")
        if rate is None and (correction_rate or late_error_rate):
            message += "; sem resultado passou/falhou, a média de nota não desconta o retrabalho, veja as taxas"
        return PerformanceBlock("desempenho_ferramenta", OK, base, rate, _mean(scores), message,
                                correction_rate, late_error_rate)

    def _indicative(self, records: Sequence[ExecutionRecord]) -> IndicativeBlock:
        judged = [r for r in records if r.evaluation and not r.evaluation.is_measurement]
        base = Base.of(judged)
        if len(judged) < self.min_samples:
            return IndicativeBlock("indicio", INSUFFICIENT, base, None,
                                   "indício (avaliação por modelo ou relato não reproduzido); " +
                                   _insufficient_msg(len(judged), self.min_samples,
                                                     "avaliação(ões) por modelo"))
        scores = [r.evaluation.score for r in judged if r.evaluation.score is not None]
        return IndicativeBlock("indicio", OK, base, _mean(scores),
                               "indício (avaliação por modelo ou relato não reproduzido), não é medida objetiva")

    def _preference(self, records: Sequence[ExecutionRecord]) -> PreferenceBlock:
        rated = [r for r in records if r.user_satisfaction is not None]
        base = Base.of(rated)
        if len(rated) < self.min_samples:
            return PreferenceBlock("preferencia_usuario", INSUFFICIENT, base, None,
                                   _insufficient_msg(len(rated), self.min_samples,
                                                     "nota(s) de satisfação"))
        return PreferenceBlock("preferencia_usuario", OK, base,
                               _mean(r.user_satisfaction for r in rated),
                               "preferência declarada do usuário; não mede desempenho")

    def _cost(self, records: Sequence[ExecutionRecord]) -> CostBlock:
        known = [r.cost_usd for r in records if r.cost_usd is not None]
        unknown = len(records) - len(known)
        base = Base.of(records)
        te = _mean(r.tokens_estimated for r in records if r.tokens_estimated is not None)
        ta = _mean(r.tokens_actual for r in records if r.tokens_actual is not None)
        du = _mean(r.duration_seconds for r in records if r.duration_seconds is not None)
        if len(known) < self.min_samples:
            return CostBlock(INSUFFICIENT, base, len(known), unknown, None, te, ta, du,
                             _insufficient_msg(len(known), self.min_samples,
                                               "execução(ões) com custo conhecido"))
        return CostBlock(OK, base, len(known), unknown, _mean(known), te, ta, du,
                         f"média sobre {len(known)} custo(s) conhecido(s); "
                         f"{unknown} desconhecido(s) fora da média")

    def _summary(self, kind: str, key: Tuple[str, str], records: Sequence[ExecutionRecord],
                 project_id: Optional[str] = None) -> CategorySummary:
        return CategorySummary(
            kind=kind, task_category=key[0], model_id=key[1], base=Base.of(records),
            performance=self._performance(records), model_judged=self._indicative(records),
            user_preference=self._preference(records), cost=self._cost(records),
            corrections_count=sum(len(r.corrections_needed) for r in records),
            late_errors_count=sum(len(r.late_errors) for r in records),
            project_id=project_id)

    def summarize(self) -> Dict[Tuple[str, str], CategorySummary]:
        """Desempenho geral por (categoria de tarefa, modelo exato), todos os projetos."""
        return {k: self._summary("desempenho_geral", k, v)
                for k, v in self._group(self.history.records()).items()}

    def summarize_project(self, project_id: str) -> Dict[Tuple[str, str], CategorySummary]:
        """Característica do projeto: o mesmo resumo restrito a um projeto."""
        own = [r for r in self.history.records() if r.project_id == project_id]
        return {k: self._summary("caracteristica_projeto", k, v, project_id)
                for k, v in self._group(own).items()}

    def compare(self, task_category: str, model_a: str, model_b: str) -> Comparison:
        """Compara dois modelos numa categoria. Nunca afirma vantagem sem amostra."""
        groups = self._group(self.history.records())
        pa = self._performance(groups.get((task_category, model_a), []))
        pb = self._performance(groups.get((task_category, model_b), []))
        if pa.status != OK or pb.status != OK:
            return Comparison(task_category, model_a, model_b, INSUFFICIENT, None, pa.base, pb.base,
                              f"sem histórico suficiente para comparar: {pa.base.runs} e "
                              f"{pb.base.runs} execução(ões) medidas, mínimo {self.min_samples} cada")
        metric = "success_rate" if pa.success_rate is not None and pb.success_rate is not None \
            else "mean_score"
        va, vb = getattr(pa, metric), getattr(pb, metric)
        if va is None or vb is None or va == vb:
            return Comparison(task_category, model_a, model_b, OK, None, pa.base, pb.base,
                              "sem diferença observada nesta base")
        better = model_a if va > vb else model_b
        return Comparison(task_category, model_a, model_b, OK, better, pa.base, pb.base,
                          f"{metric} observado {va:.3f} vs {vb:.3f} nesta base; "
                          "é observação local, não regra geral")

    def cross_project_aggregate(self) -> dict:
        """Entre projetos: só métricas agregadas. Sem nomes, ids ou texto."""
        rows = []
        for (cat, model), recs in sorted(self._group(self.history.records()).items()):
            s = self._summary("desempenho_geral", (cat, model), recs)
            rows.append({
                "task_category": cat, "model_id": model,
                "projects": len({r.project_id for r in recs}),
                "base": s.base.to_dict(),
                "performance": {"status": s.performance.status,
                                "success_rate": s.performance.success_rate,
                                "mean_score": s.performance.mean_score,
                                "base": s.performance.base.to_dict()},
                "model_judged": {"kind": "indicio", "status": s.model_judged.status,
                                 "mean_score": s.model_judged.mean_score,
                                 "base": s.model_judged.base.to_dict()},
                "cost": {"status": s.cost.status, "mean_usd": s.cost.mean_usd,
                         "known": s.cost.known, "unknown": s.cost.unknown},
                "corrections_count": s.corrections_count,
                "late_errors_count": s.late_errors_count,
            })
        return {"min_samples": self.min_samples, "categories": rows}
