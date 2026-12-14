from __future__ import annotations

import json

from .governance import UNTRUSTED_NOTICE
from .models import ContextPackage, Entity
from .storage import Storage


#: Seções do contrato AOP que carregam contexto OBRIGATORIO (§3.12): limites,
#: gates humanos, requisitos e critérios de aceitação. Nunca cortadas nem
#: truncadas por orçamento. Mora aqui, e não em aop.py, porque aop importa este
#: módulo — definir lá fecharia um ciclo de import.
MANDATORY_SECTIONS = ("responsabilidades", "requisitos", "hitl")


class ContextoObrigatorioNaoCabeLegado(ValueError):
    """Mesma regra da §3.12, no caminho legado do `aop-compile`."""

    def __init__(self, necessario: int, max_tokens: int, ids: list[str] | None = None):
        self.necessario, self.max_tokens = int(necessario), int(max_tokens)
        self.faltam = max(0, self.necessario - self.max_tokens)
        self.ids = list(ids or [])
        self.saidas = ["aumentar max_tokens", "escolher um modelo com janela maior",
                       "decompor a tarefa", "enxugar o contrato AOP"]
        super().__init__(
            f"O contexto obrigatório ocupa ~{self.necessario} tokens e o limite é "
            f"{self.max_tokens}: faltam {self.faltam}. Nada foi compilado. "
            "Saídas: " + "; ".join(self.saidas) + ".")


def _obrigatorio(entity) -> bool:
    """Entidade que carrega contexto obrigatório, pela seção AOP ou pelo tipo."""
    return (entity.metadata.get("aop_section") in MANDATORY_SECTIONS
            or entity.kind in {"decision", "evidence", "requirement"})


class TokenEstimator:
    def __init__(self, chars_per_token: float = 4.0):
        self.chars_per_token = chars_per_token

    def estimate(self, value: object) -> int:
        return max(1, int(len(json.dumps(value, ensure_ascii=False)) / self.chars_per_token))


class ContextCompiler:
    order = ("file", "decision", "bug", "fact", "checkpoint", "requirement", "evidence")

    def __init__(self, storage: Storage, estimator: TokenEstimator | None = None):
        self.storage = storage
        self.estimator = estimator or TokenEstimator()

    def compile(self, task_id: str, goal: str, max_tokens: int = 2000, constraints: list[str] | None = None, max_memory_tokens: int | None = None, max_file_tokens: int | None = None, allowed_scopes: list[str] | None = None) -> ContextPackage:
        task = self.storage.get(task_id)
        if not task or task.kind != "task":
            raise KeyError(task_id)
        # O pacote legado seguia sem aviso nenhum: o caminho do `aop-compile` entregava
        # memória recuperada como se fosse instrução confiável (R10).
        restricoes = [UNTRUSTED_NOTICE, *(constraints or [])]
        package = ContextPackage(current_task=task.to_dict(), goal=goal, constraints=restricoes)
        budget = max_tokens - self.estimator.estimate(package.to_dict())
        memory_budget = max_memory_tokens if max_memory_tokens is not None else budget
        file_budget = max_file_tokens if max_file_tokens is not None else budget
        candidates = self._candidates(task, allowed_scopes)

        # O obrigatório entra inteiro, antes de qualquer corte (§3.12). Se nem ele
        # cabe, não se compila nada: devolver um pacote sem os limites e os gates
        # do contrato é pior do que não devolver pacote nenhum.
        quarantined_mandatory = [
            e.id for e in candidates
            if _obrigatorio(e) and e.metadata.get("review") in {"quarantined", "rejected"}
        ]
        if quarantined_mandatory:
            raise ValueError(f"Conteúdo obrigatório em quarentena; revise antes de compilar: {quarantined_mandatory}")
        candidates = [e for e in candidates if e.metadata.get("review") not in {"quarantined", "rejected"}]
        obrigatorios = [e for e in candidates if _obrigatorio(e)]
        custo_obrigatorio = sum(self.estimator.estimate(e.to_dict()) for e in obrigatorios)
        if custo_obrigatorio > budget:
            raise ContextoObrigatorioNaoCabeLegado(
                necessario=custo_obrigatorio + self.estimator.estimate(package.to_dict()),
                max_tokens=max_tokens, ids=[e.id for e in obrigatorios])

        for entity in candidates:
            value = entity.to_dict()
            cost = self.estimator.estimate(value)
            category_budget = file_budget if entity.kind == "file" else memory_budget
            if (cost > budget or cost > category_budget) and not _obrigatorio(entity):
                package.omitted_ids.append(entity.id)
                continue
            if entity.kind == "checkpoint":
                if package.previous_checkpoint is None:
                    package.previous_checkpoint = value
            else:
                # requirement e evidence sao obrigatorios (3.12) e passaram a entrar
                # em candidates; caem em relevant_facts por nao terem balde proprio
                # no ContextPackage legado, em vez de levantar KeyError.
                destino = {"file": "relevant_files", "decision": "relevant_decisions",
                           "fact": "relevant_facts", "bug": "relevant_bugs"}.get(entity.kind, "relevant_facts")
                getattr(package, destino).append(value)
            budget -= cost
            if entity.kind == "file":
                file_budget -= cost
            else:
                memory_budget -= cost
        package.token_estimate = self.estimator.estimate(package.to_dict())
        if package.token_estimate > max_tokens:
            # O caminho legado nao tinha verificacao final de teto: devolvia 5608
            # tokens para um teto de 5000, em silencio. Mesma regra do atual.
            raise ContextoObrigatorioNaoCabeLegado(
                necessario=package.token_estimate, max_tokens=max_tokens,
                ids=[e.id for e in obrigatorios])
        self.storage.metric("context_tokens", package.token_estimate, {"task": task_id, "budget": max_tokens})
        return package

    def _candidates(self, task: Entity, allowed_scopes: list[str] | None = None) -> list[Entity]:
        scopes = set(allowed_scopes) if allowed_scopes is not None else None
        stale = {"orphaned", "superseded", "deleted", "rejected"}
        entities = [x for x in self.storage.list() if x.id != task.id and x.kind in self.order and x.status not in stale and (scopes is None or x.scope in scopes)]
        def score(entity: Entity) -> tuple[int, str]:
            relation = 0 if entity.id in task.relations or task.id in entity.relations else 1
            scope = 0 if entity.scope == task.scope else 1
            kind = self.order.index(entity.kind) if entity.kind in self.order else 99
            return relation * 10 + scope * 3 + kind, entity.updated_at
        return sorted(entities, key=score)
