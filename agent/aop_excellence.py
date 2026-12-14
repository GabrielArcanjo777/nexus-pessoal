"""Ponte AOP/ContextForge → Excellence Engine (§16, item 3).

Traduz o pacote de contexto **já compilado** para o vocabulário do Excellence
Engine: intenção, restrições, gates humanos, requisitos e critérios de aceitação,
cada um com sua proveniência.

Três coisas que este módulo deliberadamente **não** faz:

- **Não cria um segundo sistema de memória** (princípio 7 do pedido do usuário).
  Ele consome `ContextPort.compile`, que já lê o AOP sincronizado, a memória e a
  recuperação híbrida. Nada é reindexado, nada é persistido aqui.
- **Não reanaliza o contrato.** Reaproveita `_subsection` do compilador em vez de
  reescrever o parser; duplicar a extração seria criar uma segunda verdade.
- **Não decide estratégia, modelo nem skill.** Isso é do Excellence Engine. Aqui
  só se entrega o contexto no formato que ele espera.

E uma que faz questão de fazer: quando o contexto obrigatório não cabe no
orçamento, a exceção da §3.12 **sobe**. Entregar ao planejador uma visão sem as
restrições e sem os gates humanos seria pior do que não entregar nada.
"""
from __future__ import annotations

from typing import Any

from .compiler import MANDATORY_SECTIONS, _subsection

#: Prefixo que o compilador dá às linhas vindas da seção HITL do contrato.
HITL_PREFIX = "HITL:"


#: De qual seção do contrato AOP cada seção do pacote é derivada. Serve de
#: recuo para a proveniência: o compilador deduplica fontes por id, então a
#: segunda seção alimentada pela mesma entidade fica sem registro próprio —
#: `criterios_aceite` sai de "Requisitos", `restricoes` sai de
#: "Responsabilidades ### Limites" e de "Supervisão humana". Sem o recuo, um
#: item obrigatório chegaria ao planejador sem dizer de onde veio.
SECAO_DE_ORIGEM = {
    "criterios_aceite": ("requisitos",),
    "restricoes": ("responsabilidades", "requisitos"),
    "requisitos": ("criterios_aceite",),
}


def _fontes_da_secao(pacote: dict[str, Any], secao: str) -> list[dict[str, Any]]:
    fontes = pacote.get("sources", [])
    proprias = [f for f in fontes if f.get("section") == secao]
    if proprias:
        return proprias
    for origem in SECAO_DE_ORIGEM.get(secao, ()):
        herdadas = [f for f in fontes if f.get("section") == origem]
        if herdadas:
            return [{**f, "section": secao, "inherited_from": origem} for f in herdadas]
    return []


def _com_proveniencia(textos: list[str], fontes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cada item carrega a fonte da sua seção, quando houver uma só.

    Com várias fontes na mesma seção não dá para dizer qual linha veio de qual
    sem inventar: nesse caso devolve-se a lista toda, e quem consome decide.
    """
    if len(fontes) == 1:
        return [{"text": t, "source": fontes[0]} for t in textos]
    return [{"text": t, "sources": fontes} for t in textos]


def excellence_view(core, project: str, goal: str, role: str = "executor",
                    max_tokens: int = 3000, agent: str = "nexus") -> dict[str, Any]:
    """Visão do contexto do projeto no vocabulário do Excellence Engine.

    Levanta `compiler.ContextoObrigatorioNaoCabe` quando o obrigatório não cabe —
    o chamador não recebe visão mutilada.
    """
    pacote = core.compile(project, goal, role=role, max_tokens=max_tokens, agent=agent)
    secoes = pacote.get("sections", {})

    restricoes_cruas = list(secoes.get("restricoes") or [])
    gates = [t for t in restricoes_cruas if t.strip().startswith(HITL_PREFIX)]
    limites = [t for t in restricoes_cruas if not t.strip().startswith(HITL_PREFIX)]

    requisitos_texto = "\n".join(secoes.get("requisitos") or [])
    entregaveis_texto = _subsection(requisitos_texto, "Entreg[áa]veis", "Deliverables")
    entregaveis = [linha.strip("-* ").strip()
                   for linha in entregaveis_texto.splitlines() if linha.strip().startswith(("-", "*"))]

    return {
        "project": pacote["project"],
        "goal": goal,
        "role": pacote.get("role"),
        # --- obrigatório (§3.12): nunca cortado nem truncado ---
        "human_gates": _com_proveniencia(gates, _fontes_da_secao(pacote, "restricoes")),
        "constraints": _com_proveniencia(limites, _fontes_da_secao(pacote, "restricoes")),
        "requirements": _com_proveniencia(list(secoes.get("requisitos") or []),
                                          _fontes_da_secao(pacote, "requisitos")),
        "acceptance_criteria": _com_proveniencia(list(secoes.get("criterios_aceite") or []),
                                                 _fontes_da_secao(pacote, "criterios_aceite")),
        "decisions": _com_proveniencia(list(secoes.get("decisoes") or []),
                                       _fontes_da_secao(pacote, "decisoes")),
        "evidence_required": _com_proveniencia(list(secoes.get("evidencias") or []),
                                               _fontes_da_secao(pacote, "evidencias")),
        # Os entregáveis vivem dentro de Requisitos no modelo AOP e podem não
        # existir. Lista vazia é resposta honesta; não se inventa entregável.
        "deliverables": entregaveis,
        # --- complementar: pode ter sido cortado pelo orçamento ---
        "background": list(secoes.get("contexto") or []),
        "responsibilities": list(secoes.get("responsabilidades") or []),
        "pending": list(secoes.get("pendencias") or []),
        # --- rastreabilidade ---
        "provenance": list(pacote.get("sources", [])),
        "omitted": list(pacote.get("omitted", [])),
        "mandatory_sections": list(MANDATORY_SECTIONS),
        "token_estimate": pacote.get("token_estimate"),
        "max_tokens": pacote.get("max_tokens"),
        "untrusted_notice": pacote.get("notice"),
    }


def mandatory_is_complete(view: dict[str, Any]) -> dict[str, Any]:
    """Confere que nada obrigatório saiu em `omitted`.

    Rede de segurança para quem consome a visão: se o compilador um dia voltar a
    cortar obrigatório, quem lê descobre aqui em vez de agir sem os limites.
    """
    cortadas = {item.get("section") for item in view.get("omitted", [])}
    violadas = sorted(cortadas & set(view.get("mandatory_sections", [])))
    return {"ok": not violadas, "sections_cut": violadas,
            "detail": ("nenhuma seção obrigatória foi cortada" if not violadas
                       else f"seções obrigatórias cortadas: {', '.join(violadas)}")}


__all__ = ["excellence_view", "mandatory_is_complete", "HITL_PREFIX"]
