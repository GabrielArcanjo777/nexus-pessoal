"""Contexto da requisição: quem está agindo.

O painel define o ator (user_id/org_id da sessão) no início de cada requisição;
o `Storage` o anexa a todo evento gravado. Sem ator (CLI, testes, MCP), nada muda.
Email não entra: a trilha de auditoria identifica por id, sem espalhar dado pessoal.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

_ACTOR: ContextVar[dict[str, Any] | None] = ContextVar("nexus_actor", default=None)


def current_actor() -> dict[str, Any] | None:
    return _ACTOR.get()


def _normalize(actor: dict[str, Any] | None) -> dict[str, Any] | None:
    if not actor:
        return None
    normalized: dict[str, Any] = {"user_id": str(actor["user_id"]), "org_id": str(actor["org_id"])}
    if actor.get("roles"):
        normalized["roles"] = sorted(str(role) for role in actor["roles"])
    return normalized


def set_actor(actor: dict[str, Any] | None) -> None:
    _ACTOR.set(_normalize(actor))


@contextmanager
def actor_scope(actor: dict[str, Any] | None) -> Iterator[None]:
    token = _ACTOR.set(_normalize(actor))
    try:
        yield
    finally:
        _ACTOR.reset(token)


__all__ = ["actor_scope", "current_actor", "set_actor"]
