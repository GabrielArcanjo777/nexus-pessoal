"""Costura isolada para automação de navegador (regra L6).

**Não há automação implementada aqui, e isso é deliberado.** Este módulo existe
para que, se um dia houver, ela caiba atrás da `ProviderPort` sem que o Core
precise saber — e para que a ausência seja declarada em vez de fingida.

Por que não implementar agora:

- O plano mestre (§3.3) proíbe acoplar o produto ao DOM de um site específico, e
  proíbe contornar autenticação, CAPTCHA, paywall ou limite de serviço.
- Automatizar uma sessão web autenticada do usuário exige entrar em contas, o que
  a §5.9 manda submeter a aprovação humana específica.
- O fallback manual (`ManualProvider`) já cumpre o critério de saída da Fase 3
  sem nada disso.

Se for implementado, o contrato é: trocar apenas `BrowserProvider.send` e
`availability`, sem tocar em `gateway.py`, no Core nem na memória. Mudança de
interface do site deve virar `InterfaceChanged`, sessão caída deve virar
`SessionExpired`, e nenhuma das duas pode corromper contexto ou histórico.
"""
from __future__ import annotations

from typing import Any

from .gateway import Availability, ConnectionState, ProviderPort, ProviderUnavailable

MOTIVO = (
    "Automação de navegador não implementada. O fallback manual cobre o fluxo "
    "hoje. Automatizar uma sessão autenticada exigiria entrar na conta do "
    "usuário, o que precisa de aprovação humana específica."
)


class BrowserProvider(ProviderPort):
    """Adapter substituível. Declara-se indisponível, em vez de simular sucesso."""

    name = "browser"
    mode = "auto"

    def availability(self) -> Availability:
        # BLOCKED, não UNAVAILABLE: a §3.3 trata a via de sessão web como uma via
        # a investigar, e enquanto os termos do provedor não forem verificados ela
        # fica bloqueada e documentada — não é falta de configuração.
        return Availability(False, MOTIVO,
                            requires=["implementação do adapter", "aprovação humana para sessão autenticada"],
                            cost="desconhecido", state=ConnectionState.BLOCKED)

    def capabilities(self) -> set[str]:
        return set()

    def limits(self) -> dict[str, Any]:
        return {"max_input_tokens": None, "timeout_seconds": None, "cost": "desconhecido",
                "nota": "sem implementação; substituível sem tocar no Core"}

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        raise ProviderUnavailable(MOTIVO, self.name)


__all__ = ["BrowserProvider", "MOTIVO"]
