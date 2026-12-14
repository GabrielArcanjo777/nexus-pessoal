"""LLM Gateway — camada de adaptadores de provedor.

Regras de fronteira (ARCHITECTURE.md §1):

- **L2** o Core não conhece nome de modelo nem adapter concreto: fala por `ProviderPort`.
- **L4** o Gateway não escreve em memória, banco ou vault. Quem persiste é o Core —
  aqui, a classe `Gateway`, que usa o `ContextPort`.
- **L5** falha de provedor não corrompe contexto nem histórico, e o Core continua
  funcionando sem nenhum adapter.
- **L6** automação de navegador vive em módulo próprio, substituível (`browser_adapter.py`).

O fallback manual não é consolo: é um caminho de primeira classe. Ele compila o
contexto, entrega o prompt pronto e registra a resposta com a mesma proveniência
de um envio automático — sem nada sair da máquina.
"""
from __future__ import annotations

import hashlib
import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import now_iso

#: Validade de um pacote preparado para envio automático.
AUTO_PREPARED_TTL = timedelta(minutes=20)
#: No fallback manual o prompt sai da máquina pelas mãos do usuário, e a
#: resposta pode voltar horas depois; o prazo cobre levar e trazer.
MANUAL_PREPARED_TTL = timedelta(hours=24)
#: Idade mínima de uma trava `sending` para o humano poder liberá-la: abaixo
#: disso um envio legítimo ainda pode estar em curso (timeouts dos adaptadores
#: ficam bem abaixo deste valor).
INTERRUPTED_SEND_MIN_AGE = timedelta(minutes=15)

class ConnectionState(Enum):
    """Os dez estados que a §3.3 enumera para conexão e sessão.

    Um booleano `available` não distingue "não configurado" de "proibido pelos
    termos do provedor" nem de "limite de taxa": são situações com saídas
    diferentes para quem opera, e o plano pede que apareçam como tais.
    """

    PLANNED = "planejado"
    UNAVAILABLE = "indisponivel"
    NOT_CONFIGURED = "nao_configurado"
    CONNECTING = "conectando"
    READY = "pronto"
    BUSY = "ocupado"
    SESSION_EXPIRED = "sessao_expirada"
    RATE_LIMITED = "limite_de_taxa"
    ERROR = "erro"
    BLOCKED = "bloqueado"


class StreamEvent(Enum):
    """Eventos de uma resposta em streaming."""

    STARTED = "started"
    DELTA = "delta"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(slots=True)
class StreamChunk:
    """Um evento do fluxo. `text` só tem conteúdo em DELTA."""

    type: StreamEvent
    text: str = ""
    execution: str | None = None


# --------------------------------------------------------------------- erros
class GatewayError(RuntimeError):
    """Base de toda falha de provedor. Nunca escapa sem ser registrada."""

    kind = "gateway_error"

    def __init__(self, message: str, provider: str = "desconhecido", retryable: bool = False):
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class ProviderUnavailable(GatewayError):
    """Provedor não configurado, sem credencial ou sem implementação."""
    kind = "provider_unavailable"


class ProviderTimeout(GatewayError):
    """Estourou o tempo. Retentável."""
    kind = "provider_timeout"

    def __init__(self, message: str, provider: str = "desconhecido"):
        super().__init__(message, provider, retryable=True)


class SessionExpired(GatewayError):
    """Sessão autenticada caiu. Exige ação humana, não retry automático."""
    kind = "session_expired"


class InterfaceChanged(GatewayError):
    """A interface do provedor mudou e o adapter não reconhece mais a resposta."""
    kind = "interface_changed"


# ------------------------------------------------------------------ contratos
@dataclass(slots=True)
class Availability:
    available: bool
    reason: str = ""
    requires: list[str] = field(default_factory=list)
    cost: str = "desconhecido"
    #: Estado da §3.3. Quando omitido, deriva-se de `available` e `requires`:
    #: faltar credencial é NOT_CONFIGURED, não "indisponível" genérico.
    state: ConnectionState | None = None

    def resolved_state(self) -> ConnectionState:
        if self.state is not None:
            return self.state
        if self.available:
            return ConnectionState.READY
        return ConnectionState.NOT_CONFIGURED if self.requires else ConnectionState.UNAVAILABLE

    def to_dict(self) -> dict[str, Any]:
        return {"available": self.available, "reason": self.reason, "requires": list(self.requires),
                "cost": self.cost, "state": self.resolved_state().name}


class ProviderPort(ABC):
    """Interface comum. Dois métodos obrigatórios; o resto tem padrão honesto."""

    name: str = "abstrato"
    #: "auto" envia sozinho; "manual" devolve o prompt para o humano levar.
    mode: str = "auto"
    #: O provedor retoma a conversa do lado dele? Se não, o NEXUS reenvia o
    #: histórico necessário a cada turno, dentro do orçamento (§3.3).
    resumes_conversation: bool = False

    @abstractmethod
    def availability(self) -> Availability:
        """Diz, sem efeito colateral, se dá para usar — e o que falta se não der."""

    @abstractmethod
    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        """Devolve {"text": str, "model": str|None, "usage": dict|None}."""

    def capabilities(self) -> set[str]:
        return {"text"}

    def limits(self) -> dict[str, Any]:
        #: Nunca devolva 0 por omissão: sem medida, o custo é desconhecido (invariante S1).
        return {"max_input_tokens": None, "timeout_seconds": None, "cost": "desconhecido"}


class ProviderRegistry:
    """Registro substituível. Nenhum provedor é obrigatório para o Core funcionar."""

    def __init__(self) -> None:
        self._providers: dict[str, ProviderPort] = {}

    def register(self, provider: ProviderPort) -> ProviderPort:
        self._providers[provider.name] = provider
        return provider

    def get(self, name: str) -> ProviderPort:
        if name not in self._providers:
            raise ProviderUnavailable(f"Provedor não registrado: {name}. Registrados: {sorted(self._providers)}", name)
        return self._providers[name]

    def names(self) -> list[str]:
        return sorted(self._providers)

    def status(self) -> list[dict[str, Any]]:
        """O que o usuário precisa ver: quem existe, quem dá para usar e por quê não."""
        return [{"name": p.name, "mode": p.mode, "capabilities": sorted(p.capabilities()),
                 "resumes_conversation": getattr(p, "resumes_conversation", False),
                 "limits": p.limits(), **p.availability().to_dict()}
                for p in (self._providers[n] for n in self.names())]


# -------------------------------------------------------------------- gateway
class Gateway:
    """Orquestra envio e recebimento, e registra tudo com proveniência.

    O registro é feito em duas entidades (contratos §2.3 e §2.4 da Fase 1):
    uma `session` por troca e uma `message` por turno. Mensagens vindas de fora
    nascem com `confianca="nao_confiavel"` — invariante M1.
    """

    def __init__(self, core, registry: ProviderRegistry | None = None):
        self.core = core
        self.registry = registry or ProviderRegistry()

    # ------------------------------------------------------------- preparação
    def prepare(self, project: str, goal: str, role: str = "executor", max_tokens: int = 3000,
                agent: str = "nexus", provider: str = "manual") -> dict[str, Any]:
        """Compila o contexto e abre a sessão. Não envia nada a lugar nenhum."""
        slug = self.core.resolve_project(project)["slug"]
        package = self.core.compile(slug, goal, role=role, max_tokens=max_tokens, agent=agent)
        prompt = self.core.render(package)
        session = self.core.memory.state.create(
            "session", f"Sessão: {goal}", goal,
            scope=f"aop/{slug}", origin=f"agent:{agent}", status="open",
            tags=["gateway", provider],
            metadata={"aop_project": slug, "provider": provider, "role": role, "agent": agent,
                      "started_at": now_iso(), "max_tokens": max_tokens,
                      "token_estimate": package.get("token_estimate"),
                      # Sem medida não há custo: zero seria mentira barata (invariante S1).
                      "cost": "desconhecido", "phase": 3},
        )
        self.core.memory.state.create(
            "message", f"Prompt: {goal}", prompt,
            scope=f"aop/{slug}", origin=f"agent:{agent}", status="active",
            relations=[session.id], tags=["gateway", "prompt"],
            metadata={"session": session.id, "papel_msg": "usuario", "provider": provider,
                      "confianca": "confiavel", "aop_project": slug, "instante": now_iso()},
        )
        return {"session": session.id, "project": slug, "goal": goal, "prompt": prompt,
                "token_estimate": package.get("token_estimate"), "provider": provider,
                "omitted": package.get("omitted", [])}

    def write_prompt(self, prepared: dict[str, Any], destination: str | Path) -> Path:
        """Grava o prompt para o fluxo assistido de copiar e colar."""
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prepared["prompt"], encoding="utf-8")
        return path

    # ------------------------------------------------------------- recebimento
    def complete(self, session_id: str, response_text: str, provider: str = "manual",
                 model: str | None = None, usage: dict[str, Any] | None = None) -> dict[str, Any]:
        """Registra a resposta e fecha a sessão. Serve ao manual e ao automático."""
        session = self.core.memory.state.require(session_id, "session")
        slug = session.metadata.get("aop_project")
        message = self.core.memory.state.create(
            "message", f"Resposta: {session.title.removeprefix('Sessão: ')}", response_text,
            scope=session.scope, origin=f"provider:{provider}", status="active",
            relations=[session.id], tags=["gateway", "resposta"],
            metadata={"session": session.id, "papel_msg": "assistente", "provider": provider,
                      "model": model or "desconhecido",
                      # Resposta de modelo é dado não confiável, sempre (invariante M1).
                      "confianca": "nao_confiavel", "aop_project": slug, "instante": now_iso(),
                      "usage": usage or {}, "reliability": "nao-classificado"},
        )
        self.core.memory.state.update(
            session.id, status="completed",
            metadata={**session.metadata, "finished_at": now_iso(), "model": model or "desconhecido",
                      "response": message.id, "usage": usage or {},
                      "cost": (usage or {}).get("cost", "desconhecido")},
        )
        return {"session": session.id, "message": message.id, "provider": provider, "model": model or "desconhecido"}

    # --------------------------------------------------------------- automático
    def send(self, provider_name: str, project: str, goal: str, role: str = "executor",
             max_tokens: int = 3000, agent: str = "nexus") -> dict[str, Any]:
        """Caminho automático. Qualquer falha é registrada e **não** corrompe nada."""
        provider = self.registry.get(provider_name)
        disponibilidade = provider.availability()
        if not disponibilidade.available:
            raise ProviderUnavailable(disponibilidade.reason or f"{provider_name} indisponível", provider_name)
        if provider.mode != "auto":
            raise ProviderUnavailable(
                f"{provider_name} é de modo manual: use prepare() e complete().", provider_name)

        prepared = self.prepare(project, goal, role=role, max_tokens=max_tokens, agent=agent, provider=provider_name)
        try:
            resultado = provider.send(prepared["prompt"], {"token_estimate": prepared["token_estimate"]})
        except GatewayError as error:
            self._record_failure(prepared["session"], provider_name, error)
            raise
        except Exception as error:  # adapter mal comportado não derruba o Core
            wrapped = GatewayError(f"Falha inesperada em {provider_name}: {error}", provider_name)
            self._record_failure(prepared["session"], provider_name, wrapped)
            raise wrapped from error
        return {**self.complete(prepared["session"], resultado.get("text", ""), provider_name,
                                resultado.get("model"), resultado.get("usage")),
                "prompt_tokens_estimate": prepared["token_estimate"]}

    def _record_failure(self, session_id: str, provider_name: str, error: GatewayError) -> None:
        """A sessão fica `failed` com o motivo. Nenhuma memória de projeto é escrita."""
        session = self.core.memory.state.require(session_id, "session")
        self.core.memory.state.update(
            session.id, status="failed",
            metadata={**session.metadata, "finished_at": now_iso(), "error_kind": error.kind,
                      "error": str(error), "retryable": error.retryable},
        )
        self.core.storage.append_event("gateway_failed", session.id,
                                       {"provider": provider_name, "kind": error.kind, "retryable": error.retryable})

    # ------------------------------------------------------------------ estado
    def status(self) -> dict[str, Any]:
        """Limitações e permissões visíveis — critério de saída da Fase 3."""
        return {"providers": self.registry.status(),
                "manual_fallback": "sempre disponível; nada sai da máquina",
                "note": "Respostas de modelo são registradas como dado não confiável."}

    def history(self, project: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sessions = [e for e in self.core.storage.list("session")
                    if project is None or e.metadata.get("aop_project") == project]
        sessions.sort(key=lambda e: e.created_at, reverse=True)
        return [{"id": e.id, "goal": e.body, "status": e.status, "provider": e.metadata.get("provider"),
                 "model": e.metadata.get("model", "desconhecido"), "cost": e.metadata.get("cost", "desconhecido"),
                 "started_at": e.metadata.get("started_at"), "finished_at": e.metadata.get("finished_at"),
                 "error": e.metadata.get("error")}
                for e in sessions[:limit]]

    # ------------------------------------------------------- conversa (5A.2)
    def start_conversation(self, project: str, goal: str, agent: str = "nexus",
                           role: str = "executor") -> dict[str, Any]:
        """Abre uma conversa do projeto. Os turnos vêm depois, um a um (§3.3)."""
        slug = self.core.resolve_project(project)["slug"]
        entidade = self.core.memory.state.create(
            "conversation", f"Conversa: {goal}", goal,
            scope=f"aop/{slug}", origin=f"agent:{agent}", status="open",
            tags=["gateway", "conversa"],
            metadata={"aop_project": slug, "role": role, "agent": agent,
                      "started_at": now_iso(), "turns": 0},
        )
        return {"id": entidade.id, "project": slug, "goal": goal, "status": "open", "turns": 0}

    def conversation(self, conversation_id: str) -> dict[str, Any]:
        entidade = self.core.memory.state.require(conversation_id, "conversation")
        turnos = sorted(
            (t for t in self.core.storage.list("turn") if t.metadata.get("conversation") == conversation_id),
            key=lambda t: t.metadata.get("index", 0))
        return {"id": entidade.id, "project": entidade.metadata.get("aop_project"),
                "goal": entidade.body, "status": entidade.status,
                "turns": [self._turn_dict(t) for t in turnos]}

    def list_conversations(self, project: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Conversas do projeto (ou de todos), da mais recente para a mais antiga.

        Somente leitura: não cria, não atualiza e não anexa evento. Serve ao
        painel para retomar uma conversa anterior. `updated_at` é o maior entre
        o da conversa e o do último turno, porque a mudança de status do turno
        não toca a entidade da conversa.
        """
        if not isinstance(limit, int) or limit < 1 or limit > 200:
            raise ValueError("limit deve ficar entre 1 e 200")
        slug = None
        if project:
            try:
                slug = self.core.resolve_project(project)["slug"]
            except KeyError:
                # Projeto desconhecido não tem conversa; lista vazia, sem erro.
                slug = project
        conversas = [c for c in self.core.storage.list("conversation")
                     if slug is None or c.metadata.get("aop_project") == slug]
        if not conversas:
            return []
        ids = {c.id for c in conversas}
        ultimos: dict[str, Any] = {}
        contagem: dict[str, int] = {}
        for turno in self.core.storage.list("turn"):
            dono = turno.metadata.get("conversation")
            if dono not in ids:
                continue
            contagem[dono] = contagem.get(dono, 0) + 1
            atual = ultimos.get(dono)
            if atual is None or int(turno.metadata.get("index") or 0) > int(atual.metadata.get("index") or 0):
                ultimos[dono] = turno
        itens = []
        for c in conversas:
            ultimo = ultimos.get(c.id)
            atualizado = max(c.updated_at, ultimo.updated_at) if ultimo is not None else c.updated_at
            itens.append({
                "id": c.id, "project": c.metadata.get("aop_project"), "goal": c.body,
                "status": c.status, "turn_count": contagem.get(c.id, 0),
                "last_turn": None if ultimo is None else {
                    "index": ultimo.metadata.get("index"), "status": ultimo.status,
                    "at": ultimo.metadata.get("instante") or ultimo.created_at,
                },
                "started_at": c.metadata.get("started_at") or c.created_at,
                "updated_at": atualizado,
            })
        # Desempate pelo número do id (CONV-1000 vem depois de CONV-999).
        itens.sort(key=lambda item: (item["updated_at"],
                                     int(item["id"].rsplit("-", 1)[-1]) if item["id"].rsplit("-", 1)[-1].isdigit() else 0),
                   reverse=True)
        return itens[:limit]

    def executions(self, turn_id: str) -> list[dict[str, Any]]:
        execucoes = [e for e in self.core.storage.list("execution") if e.metadata.get("turn") == turn_id]
        execucoes.sort(key=lambda e: e.created_at)
        return [self._execution_dict(e) for e in execucoes]

    @staticmethod
    def _turn_dict(entidade) -> dict[str, Any]:
        m = entidade.metadata
        return {"id": entidade.id, "index": m.get("index"), "conversation": m.get("conversation"),
                "message": entidade.body, "context_tokens": m.get("context_tokens"),
                "context_digest": m.get("context_digest"), "history_resent": m.get("history_resent"),
                "prompt_sent": m.get("prompt_sent", ""), "prepared_id": m.get("prepared_id"), "status": entidade.status}

    @staticmethod
    def _execution_dict(entidade) -> dict[str, Any]:
        m = entidade.metadata
        return {"id": entidade.id, "turn": m.get("turn"), "provider": m.get("provider"),
                "model": m.get("model", "desconhecido"), "status": entidade.status,
                "tokens_estimated": m.get("tokens_estimated"), "tokens_actual": m.get("tokens_actual"),
                "duration_ms": m.get("duration_ms"), "cost": m.get("cost", "desconhecido"),
                "started_at": m.get("started_at"), "finished_at": m.get("finished_at"),
                "partial": m.get("partial", ""), "safe_to_retry": m.get("safe_to_retry", False),
                # Campos da §3.12, presentes desde já para não exigir migração depois.
                "evaluation": m.get("evaluation"), "evaluation_method": m.get("evaluation_method"),
                "response": entidade.body, "error": m.get("error")}

    def _history_text(self, conversation_id: str, budget_tokens: int) -> str:
        """Histórico dos turnos anteriores, do mais recente para trás, até o orçamento.

        §3.3: quando o provedor não retoma a conversa, o NEXUS reenvia o
        histórico **necessário**, dentro do orçamento — não o histórico inteiro.
        """
        if budget_tokens <= 0:
            return ""
        blocos: list[str] = []
        usado = 0
        for turno in reversed(self.conversation(conversation_id)["turns"]):
            respostas = [e for e in self.executions(turno["id"]) if e["response"]]
            texto = f"Pergunta: {turno['message']}"
            if respostas:
                texto += f"\nResposta: {respostas[-1]['response']}"
            custo = max(1, len(texto) // 4)
            if usado + custo > budget_tokens:
                break
            blocos.append(texto)
            usado += custo
        return "\n\n".join(reversed(blocos))

    def prepare_turn_from_package(self, provider_name: str, message: str, package: dict[str, Any],
                                  plan: dict[str, Any], conversation_id: str | None = None,
                                  max_tokens: int = 3000, agent: str = "nexus") -> dict[str, Any]:
        """Congela o pacote compilado pelo Planner para revisão e envio idêntico."""
        if not message.strip():
            raise ValueError("Mensagem obrigatória para preparar o envio.")
        provider = self.registry.get(provider_name)
        availability = provider.availability()
        # Manual também congela o pacote: o humano leva exatamente estes bytes e
        # traz a resposta por `record_manual_turn`, sem recompilação no meio.
        if not availability.available or provider.mode not in {"auto", "manual"}:
            raise ProviderUnavailable(availability.reason or f"{provider_name} não aceita envio.", provider_name)
        project = str(package.get("project", {}).get("slug") or "")
        if not project or str(package.get("goal") or "") != message:
            raise ValueError("O pacote do Planner não corresponde ao projeto/mensagem solicitados.")
        role = str(package.get("role") or "executor")
        if int(package.get("max_tokens") or 0) != max_tokens:
            raise ValueError("O limite de tokens do pacote não corresponde ao limite aprovado.")

        if conversation_id:
            conversation = self.conversation(conversation_id)
            if conversation["project"] != project or conversation["status"] != "open":
                raise ValueError("A conversa não corresponde ao projeto ou não está aberta.")
        else:
            conversation = self.start_conversation(project, message, agent=agent, role=role)
            conversation_id = conversation["id"]

        prompt = self.core.render(package)
        resumes = bool(getattr(provider, "resumes_conversation", False))
        history_budget = max_tokens - int(package.get("token_estimate") or 0)
        history = "" if resumes else self._history_text(conversation_id, history_budget)
        prompt_snapshot = f"{history}\n\n{prompt}" if history else prompt
        # O Redactor é aplicado antes do hash: o digest identifica exatamente o
        # texto que fica armazenado e que será entregue ao adaptador.
        prompt_snapshot = self.core.storage.redactor.redact(prompt_snapshot)
        prompt_digest = hashlib.sha256(prompt_snapshot.encode("utf-8")).hexdigest()
        package_digest = hashlib.sha256(json.dumps(package, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        plan_digest = hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        # O histórico congelado só vale enquanto a conversa tiver este número de
        # turnos; se ela avançar, o pacote fica desatualizado (ver `_take_prepared`).
        turns_at_prepare = len(conversation.get("turns") or [])
        validade = MANUAL_PREPARED_TTL if provider.mode == "manual" else AUTO_PREPARED_TTL
        expires_at = (datetime.now(timezone.utc) + validade).isoformat()
        prepared = self.core.memory.state.create(
            "prepared_context", f"Contexto preparado: {message[:100]}",
            prompt_snapshot, scope=f"aop/{project}", origin=f"agent:{agent}",
            status="prepared", relations=[conversation_id],
            tags=["gateway", "prepared-context", provider_name],
            metadata={
                "conversation": conversation_id, "project": project, "message": message,
                "provider": provider_name, "role": role, "agent": agent,
                "max_tokens": max_tokens, "prompt_digest": prompt_digest,
                "package_digest": package_digest, "plan_digest": plan_digest,
                "token_estimate": max(1, len(prompt_snapshot) // 4),
                "history_resent": bool(history), "sources": package.get("sources", []),
                "provider_mode": provider.mode, "turns_at_prepare": turns_at_prepare,
                "expires_at": expires_at, "created_at": now_iso(),
            },
        )
        # O corpo já passou pelo redactor do Storage; recalcular garante que
        # metadados e payload persistido continuem vinculados byte a byte.
        prompt_digest = hashlib.sha256(prepared.body.encode("utf-8")).hexdigest()
        prepared = self.core.memory.state.update(
            prepared.id, metadata={**prepared.metadata, "prompt_digest": prompt_digest}
        )
        return {
            "id": prepared.id, "conversation": conversation_id,
            "project": project, "provider": provider_name,
            "prompt": prepared.body, "digest": prompt_digest,
            "package_digest": package_digest, "plan_digest": plan_digest,
            "token_estimate": prepared.metadata["token_estimate"],
            "history_resent": bool(history), "expires_at": expires_at,
            "mode": provider.mode,
        }

    # ------------------------------------------------ trava e pacote preparado
    def _lock_conversation(self, conversation_id: str):
        """Trava a conversa para um envio por vez (compare-and-set `open` → `sending`).

        Sem isso, dois pacotes da mesma conversa enviados ao mesmo tempo liam o
        mesmo número de turnos e gravavam dois turnos com o mesmo índice.
        """
        self.core.memory.state.require(conversation_id, "conversation")
        travada = self.core.storage.claim(conversation_id, "conversation", "open", "sending",
                                          event_type="conversation_send_started")
        if travada is None:
            raise ValueError("A conversa não está aberta ou já há um envio em andamento nela. "
                             "Aguarde a conclusão e prepare novamente.")
        return travada

    def release_interrupted_conversation(self, conversation_id: str, reason: str, *, human: bool = False,
                                         min_age: timedelta = INTERRUPTED_SEND_MIN_AGE) -> dict[str, Any]:
        """Libera uma conversa que ficou em `sending` porque o processo morreu no envio.

        Exclusiva do humano, que antes confere no provedor se a chamada chegou a
        acontecer. Nada é reenviado: a execução que estava em curso vira
        `incomplete` com `safe_to_retry=False`, porque o resultado é desconhecido
        e repetir poderia duplicar trabalho e cobrança.
        """
        if not human:
            raise PermissionError("Liberar conversa interrompida é exclusivo do humano.")
        motivo = (reason or "").strip()
        if not motivo:
            raise ValueError("Informe o que foi conferido antes de liberar a conversa.")
        conversa = self.core.memory.state.require(conversation_id, "conversation")
        if conversa.status != "sending":
            raise ValueError("A conversa não está travada em envio; não há o que liberar.")
        travada_em = datetime.fromisoformat(conversa.updated_at)
        if travada_em.tzinfo is None:
            travada_em = travada_em.replace(tzinfo=timezone.utc)
        idade = datetime.now(timezone.utc) - travada_em
        if idade < min_age:
            raise ValueError(
                f"A conversa entrou em envio há {int(idade.total_seconds() // 60)} minuto(s); um envio legítimo "
                f"pode estar em curso. Aguarde pelo menos {int(min_age.total_seconds() // 60)} minutos.")
        execucoes, turnos = [], []
        for execucao in self.core.storage.list("execution", status="running"):
            if execucao.metadata.get("conversation") != conversation_id:
                continue
            self.core.memory.state.update(
                execucao.id, status="incomplete",
                metadata={**execucao.metadata, "finished_at": now_iso(), "safe_to_retry": False,
                          "error": "Envio interrompido: o processo terminou durante a chamada; "
                                   "o resultado no provedor é desconhecido.",
                          "error_kind": "interrupted"})
            execucoes.append(execucao.id)
            turno_id = execucao.metadata.get("turn")
            if turno_id:
                self.core.memory.state.update(turno_id, status="failed")
                turnos.append(turno_id)
        atual = self.core.memory.state.require(conversation_id, "conversation")
        self.core.memory.state.update(conversation_id, metadata={
            **atual.metadata, "last_release": {"at": now_iso(), "reason": motivo, "by": "humano",
                                               "executions": execucoes}})
        if self.core.storage.claim(conversation_id, "conversation", "sending", "open",
                                   event_type="conversation_released_by_human") is None:
            raise ValueError("A conversa mudou de estado durante a liberação. Confira e tente de novo.")
        return {"conversation": conversation_id, "executions_marked_incomplete": execucoes,
                "turns_marked_failed": turnos, "reason": motivo}

    def _unlock_conversation(self, conversation_id: str) -> None:
        self.core.storage.claim(conversation_id, "conversation", "sending", "open",
                                event_type="conversation_send_finished")

    def _take_prepared(self, prepared_id: str, conversa, expected: dict[str, Any]):
        """Valida e consome o pacote revisado. Só roda com a conversa travada.

        Recusa, sem consumir: pacote de outro envio, expirado ou adulterado.
        Recusa e marca `superseded`: pacote cujo histórico congelado ficou para
        trás porque a conversa avançou depois da preparação.
        """
        candidate = self.core.memory.state.require(prepared_id, "prepared_context")
        meta = candidate.metadata
        if candidate.status != "prepared" or any(meta.get(key) != value for key, value in expected.items()):
            raise ValueError("O pacote preparado não corresponde ao envio atual ou já foi utilizado. Planeje novamente.")
        try:
            expires_at = datetime.fromisoformat(str(meta.get("expires_at", "")))
        except ValueError:
            raise ValueError("O pacote preparado não tem validade registrada. Planeje novamente.") from None
        if datetime.now(timezone.utc) >= expires_at:
            self.core.memory.state.update(candidate.id, status="expired")
            raise ValueError("O pacote preparado expirou. Planeje novamente antes de enviar.")
        digest = hashlib.sha256(candidate.body.encode("utf-8")).hexdigest()
        if digest != meta.get("prompt_digest"):
            raise ValueError("A integridade do pacote preparado foi alterada. O envio foi bloqueado.")
        turnos_agora = int(conversa.metadata.get("turns", 0))
        if meta.get("turns_at_prepare") != turnos_agora:
            self.core.memory.state.update(
                candidate.id, status="superseded",
                metadata={**meta, "superseded_at": now_iso(),
                          "superseded_reason": f"a conversa tinha {meta.get('turns_at_prepare')} turno(s) "
                                               f"na preparação e tem {turnos_agora} agora"})
            raise ValueError("A conversa avançou desde a preparação: o histórico congelado neste pacote "
                             "está desatualizado. Prepare novamente.")
        claimed = self.core.storage.claim(candidate.id, "prepared_context", "prepared", "claimed")
        if claimed is None:
            raise ValueError("Este pacote já foi utilizado ou está sendo enviado. Prepare um novo contexto.")
        self.core.memory.state.update(claimed.id, status="consumed",
                                      metadata={**claimed.metadata, "consumed_at": now_iso()})
        return claimed

    def send_turn(self, conversation_id: str, provider_name: str, message: str,
                  role: str | None = None, max_tokens: int = 3000,
                  agent: str = "nexus", prepared_id: str | None = None) -> dict[str, Any]:
        """Envia um turno. Nada é criado antes de o contexto estar válido."""
        conversa = self.core.memory.state.require(conversation_id, "conversation")
        papel = role or conversa.metadata.get("role", "executor")
        provider = self.registry.get(provider_name)
        disponibilidade = provider.availability()
        if not disponibilidade.available:
            raise ProviderUnavailable(disponibilidade.reason or f"{provider_name} indisponível", provider_name)
        if provider.mode != "auto":
            # Antes o pacote era consumido e o turno criado para só então o
            # adaptador manual recusar. O manual tem caminho próprio.
            raise ProviderUnavailable(
                f"{provider_name} é de modo manual: registre a resposta colada com record_manual_turn().",
                provider_name)

        conversa = self._lock_conversation(conversation_id)
        try:
            slug = conversa.metadata["aop_project"]
            if prepared_id:
                prepared = self._take_prepared(prepared_id, conversa, {
                    "conversation": conversation_id, "project": slug, "message": message,
                    "provider": provider_name, "role": papel, "agent": agent,
                    "max_tokens": max_tokens,
                })
                prompt_enviado = prepared.body
                tokens_contexto = max(1, len(prompt_enviado) // 4)
                historico_foi_reenviado = bool(prepared.metadata.get("history_resent"))
            else:
                # Compatibilidade com chamadas internas/CLI antigas. A interface
                # do dashboard exige prepared_id e nunca usa este caminho legado.
                pacote = self.core.compile(slug, message, role=papel, max_tokens=max_tokens, agent=agent)
                prompt = self.core.render(pacote)
                retoma = bool(getattr(provider, "resumes_conversation", False))
                folga = max_tokens - int(pacote.get("token_estimate") or 0)
                historico = "" if retoma else self._history_text(conversation_id, folga)
                prompt_enviado = f"{historico}\n\n{prompt}" if historico else prompt
                tokens_contexto = max(1, len(prompt_enviado) // 4)
                historico_foi_reenviado = bool(historico)

            turno, execucao = self._open_turn(conversa, provider_name, message, prompt_enviado,
                                              tokens_contexto, historico_foi_reenviado, prepared_id,
                                              papel, agent, status_execucao="running")

            inicio = time.perf_counter()
            try:
                resultado = provider.send(prompt_enviado, {"token_estimate": tokens_contexto})
            except Exception as error:
                self._fail_execution(execucao.id, turno.id, error, time.perf_counter() - inicio)
                raise
            decorrido = int((time.perf_counter() - inicio) * 1000)
            uso = resultado.get("usage") or {}
            self.core.memory.state.update(
                execucao.id, body=resultado.get("text", ""), status="completed",
                metadata={**execucao.metadata, "model": resultado.get("model") or "desconhecido",
                          "tokens_actual": uso.get("output_tokens"), "duration_ms": decorrido,
                          "cost": uso.get("cost", "desconhecido"), "finished_at": now_iso(),
                          "usage": uso, "safe_to_retry": True},
            )
            self.core.memory.state.update(turno.id, status="answered")
        finally:
            self._unlock_conversation(conversation_id)
        return {**self._turn_dict(self.core.memory.state.require(turno.id, "turn")),
                "execution": execucao.id}

    def record_manual_turn(self, conversation_id: str, message: str, response_text: str, *,
                           prepared_id: str, max_tokens: int = 3000, model: str | None = None,
                           role: str | None = None, agent: str = "nexus") -> dict[str, Any]:
        """Fallback manual: registra a resposta colada contra o pacote revisado.

        O humano levou exatamente o corpo congelado do pacote a outro assistente;
        aqui o turno é gravado com esse mesmo corpo como `prompt_sent`, e a
        resposta entra como dado não confiável (invariante M1). Modelo, uso e
        custo que o usuário não informar ficam desconhecidos, nunca inventados.
        """
        resposta = (response_text or "").strip()
        if not resposta:
            raise ValueError("Cole a resposta recebida antes de registrar.")
        if len(resposta) > 200_000:
            raise ValueError("Resposta acima de 200.000 caracteres.")
        if not prepared_id:
            raise ValueError("O registro manual exige o pacote preparado e revisado.")
        modelo = (model or "").strip()[:128] or "desconhecido"
        conversa = self.core.memory.state.require(conversation_id, "conversation")
        papel = role or conversa.metadata.get("role", "executor")

        conversa = self._lock_conversation(conversation_id)
        try:
            slug = conversa.metadata["aop_project"]
            prepared = self._take_prepared(prepared_id, conversa, {
                "conversation": conversation_id, "project": slug, "message": message,
                "provider": "manual", "provider_mode": "manual", "role": papel, "agent": agent,
                "max_tokens": max_tokens,
            })
            prompt = prepared.body
            turno, execucao = self._open_turn(conversa, "manual", message, prompt, max(1, len(prompt) // 4),
                                              bool(prepared.metadata.get("history_resent")), prepared_id,
                                              papel, agent, status_execucao="completed")
            self.core.memory.state.update(
                execucao.id, body=resposta,
                metadata={**execucao.metadata, "model": modelo, "finished_at": now_iso(),
                          "registered_by": "usuario", "confianca": "nao_confiavel",
                          "reliability": "nao-classificado", "usage": {}, "safe_to_retry": False},
            )
            self.core.memory.state.update(turno.id, status="answered")
        finally:
            self._unlock_conversation(conversation_id)
        return {**self._turn_dict(self.core.memory.state.require(turno.id, "turn")),
                "execution": execucao.id}

    def _open_turn(self, conversa, provider_name: str, message: str, prompt_enviado: str,
                   tokens_contexto: int, historico_foi_reenviado: bool, prepared_id: str | None,
                   papel: str, agent: str, status_execucao: str):
        """Cria turno e execução e avança o contador. Só roda com a conversa travada."""
        slug = conversa.metadata["aop_project"]
        indice = int(conversa.metadata.get("turns", 0)) + 1
        turno = self.core.memory.state.create(
            "turn", f"Turno {indice}", message,
            scope=conversa.scope, origin=f"agent:{agent}", status="sent",
            relations=[conversa.id], tags=["gateway", "turno"],
            metadata={"conversation": conversa.id, "index": indice, "aop_project": slug,
                      "context_tokens": tokens_contexto,
                      "context_digest": hashlib.sha256(prompt_enviado.encode("utf-8")).hexdigest()[:16],
                      "history_resent": historico_foi_reenviado, "prompt_sent": prompt_enviado,
                      "prepared_id": prepared_id, "role": papel, "instante": now_iso()},
        )
        atual = self.core.memory.state.require(conversa.id, "conversation")
        self.core.memory.state.update(conversa.id, metadata={**atual.metadata, "turns": indice})
        execucao = self.core.memory.state.create(
            "execution", f"Execução {provider_name} — turno {indice}", "",
            scope=conversa.scope, origin=f"provider:{provider_name}", status=status_execucao,
            relations=[turno.id], tags=["gateway", "execucao", provider_name],
            metadata={"turn": turno.id, "conversation": conversa.id, "provider": provider_name,
                      "model": "desconhecido", "tokens_estimated": tokens_contexto,
                      "tokens_actual": None, "duration_ms": None, "cost": "desconhecido",
                      "started_at": now_iso(), "finished_at": None, "safe_to_retry": True,
                      "evaluation": None, "evaluation_method": None, "aop_project": slug},
        )
        return turno, execucao

    def _fail_execution(self, execution_id: str, turn_id: str, error: Exception, segundos: float) -> None:
        """Preserva a resposta parcial e marca a execução como incompleta (§3.3).

        `safe_to_retry` fica **False**: o envio já saiu e o resultado é incerto,
        então repetir sozinho arriscaria duplicar trabalho e cobrança.
        """
        execucao = self.core.memory.state.require(execution_id, "execution")
        parcial = getattr(error, "partial", "") or ""
        self.core.memory.state.update(
            execucao.id, body=parcial, status="incomplete",
            metadata={**execucao.metadata, "finished_at": now_iso(),
                      "duration_ms": int(segundos * 1000), "partial": parcial,
                      "error": str(error), "error_kind": getattr(error, "kind", "gateway_error"),
                      "safe_to_retry": False},
        )
        self.core.memory.state.update(turn_id, status="failed")
        self.core.storage.append_event("gateway_turn_failed", turn_id,
                                       {"execution": execucao.id, "partial_chars": len(parcial),
                                        "kind": getattr(error, "kind", "gateway_error")})

    def stream_turn(self, conversation_id: str, provider_name: str, message: str, **kwargs):
        """Envia um turno emitindo eventos de fluxo.

        Nenhum adaptador atual faz streaming de verdade, e o contrato não finge
        que faz: os eventos são emitidos em torno do envio, para que os
        consumidores possam ser escritos agora. Quando um adaptador real
        suportar streaming, só ele muda.
        """
        yield StreamChunk(StreamEvent.STARTED)
        try:
            turno = self.send_turn(conversation_id, provider_name, message, **kwargs)
        except Exception as error:
            yield StreamChunk(StreamEvent.FAILED, str(error))
            raise
        execucao = self.executions(turno["id"])[-1]
        for pedaco in (execucao["response"] or "").split(". "):
            if pedaco.strip():
                yield StreamChunk(StreamEvent.DELTA, pedaco, execucao["id"])
        yield StreamChunk(StreamEvent.COMPLETED, execution=execucao["id"])


def default_registry(include_openai: bool = True, credential_store=None) -> ProviderRegistry:
    """Registro padrão. Nada aqui faz chamada de rede ao ser construído."""
    from .adapters import (
        AnthropicMessagesProvider,
        ClaudeCodeCLIProvider,
        ManualProvider,
        MockProvider,
        OpenAIResponsesProvider,
        OpenCodeCLIProvider,
    )
    from .browser_adapter import BrowserProvider

    registry = ProviderRegistry()
    registry.register(ManualProvider())
    registry.register(MockProvider())
    registry.register(BrowserProvider())
    registry.register(AnthropicMessagesProvider(credential_store=credential_store))
    registry.register(ClaudeCodeCLIProvider())
    registry.register(OpenCodeCLIProvider())
    if include_openai:
        registry.register(OpenAIResponsesProvider(credential_store=credential_store))
    return registry


__all__ = ["Gateway", "ProviderPort", "ProviderRegistry", "Availability", "default_registry",
           "GatewayError", "ProviderUnavailable", "ProviderTimeout", "SessionExpired", "InterfaceChanged"]
