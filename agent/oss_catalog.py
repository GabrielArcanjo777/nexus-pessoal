"""Catálogo de projetos open source avaliados individualmente para o NEXUS.

Regra central (plano mestre v1.4, §6): nenhum projeto entra no NEXUS por
presunção. Cada um é avaliado campo a campo; enquanto um campo não for
verificado, ele aparece como pendente. Este módulo não busca nada na internet,
não baixa código e não copia código de projeto algum: ele só lê, valida e
consulta o arquivo de dados ``docs/oss_catalog.json``.

Nenhum projeto nasce recomendado. A decisão ``recomendado`` só é aceita pelo
validador se a licença estiver verificada.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).resolve().parent.parent / "docs" / "oss_catalog.json"

#: Categorias conhecidas. Categoria fora desta lista é recusada.
CATEGORIAS: dict[str, str] = {
    "orquestracao_agentes": "Orquestração de agentes e grafos de estado",
    "indexacao_rag": "Indexação, recuperação e RAG",
    "observabilidade": "Observabilidade e rastreamento de chamadas a LLM",
    "avaliacao": "Avaliação e testes de saídas de LLM",
    "automacao_navegador": "Automação de navegador e testes end-to-end",
    "inferencia_local": "Execução local de modelos",
    "automacao_workflows": "Automação de fluxos e integrações",
}

#: Campos de avaliação da §6 do plano mestre, com a pergunta que cada um responde.
CAMPOS_AVALIACAO: dict[str, str] = {
    "relevancia": "Resolve um problema real do NEXUS?",
    "maturidade": "Versões estáveis, uso em produção, histórico de breaking changes.",
    "manutencao": "Ritmo de commits e releases, tempo de resposta a issues.",
    "comunidade": "Contribuidores ativos, dependentes, discussão pública.",
    "seguranca": "Histórico de CVEs, política de segurança, superfície de rede.",
    "dependencias": "Quantidade e peso das dependências transitivas.",
    "desempenho": "Latência e uso de memória medidos no nosso caso de uso.",
    "compatibilidade": "Compatível com Python 3.11+, Windows e o ContextForge atual.",
    "custo_manutencao": "Esforço para manter a integração ao longo do tempo.",
    "beneficio_vs_atual": "Ganho concreto em relação à implementação atual do NEXUS.",
}

STATUS_PENDENTE = "nao_verificado"
STATUS_VERIFICADO = "verificado"
STATUS_LICENCA = ("nao_verificada", "verificada")
DECISOES = ("pendente", "recomendado", "rejeitado")


class CatalogError(ValueError):
    """Dado do catálogo inválido ou consulta recusada."""


def _pendente() -> dict[str, Any]:
    return {"status": STATUS_PENDENTE, "nota": None}


def novo_projeto(
    id: str,
    nome: str,
    categoria: str,
    url: str,
    motivo: str,
) -> dict[str, Any]:
    """Cria a entrada de um projeto com todos os campos em aberto."""
    return {
        "id": id,
        "nome": nome,
        "categoria": categoria,
        "url": url,
        "url_verificada": False,
        "motivo_no_plano": motivo,
        "licenca": {"spdx": None, "status": "nao_verificada", "nota": None},
        "avaliacao": {campo: _pendente() for campo in CAMPOS_AVALIACAO},
        "decisao": "pendente",
    }


def validar_projeto(projeto: dict[str, Any]) -> None:
    """Levanta CatalogError se a entrada for inconsistente."""
    for chave in ("id", "nome", "categoria", "url", "licenca", "avaliacao", "decisao"):
        if chave not in projeto:
            raise CatalogError(f"projeto {projeto.get('id', '?')!r} sem campo {chave!r}")
    if projeto["categoria"] not in CATEGORIAS:
        raise CatalogError(f"projeto {projeto['id']!r}: categoria desconhecida {projeto['categoria']!r}")
    licenca = projeto["licenca"]
    if licenca.get("status") not in STATUS_LICENCA:
        raise CatalogError(f"projeto {projeto['id']!r}: status de licença inválido")
    if licenca["status"] == "verificada" and not licenca.get("spdx"):
        raise CatalogError(f"projeto {projeto['id']!r}: licença 'verificada' exige identificador spdx")
    avaliacao = projeto["avaliacao"]
    if set(avaliacao) != set(CAMPOS_AVALIACAO):
        faltando = sorted(set(CAMPOS_AVALIACAO) - set(avaliacao))
        extras = sorted(set(avaliacao) - set(CAMPOS_AVALIACAO))
        raise CatalogError(f"projeto {projeto['id']!r}: campos de avaliação inválidos (faltando={faltando}, extras={extras})")
    for campo, entrada in avaliacao.items():
        if entrada.get("status") not in (STATUS_PENDENTE, STATUS_VERIFICADO):
            raise CatalogError(f"projeto {projeto['id']!r}: status inválido em {campo!r}")
    if projeto["decisao"] not in DECISOES:
        raise CatalogError(f"projeto {projeto['id']!r}: decisão inválida {projeto['decisao']!r}")
    if projeto["decisao"] == "recomendado" and licenca["status"] != "verificada":
        raise CatalogError(f"projeto {projeto['id']!r}: não pode ser recomendado sem licença verificada")


def validar_catalogo(dados: dict[str, Any]) -> None:
    """Valida a estrutura completa do catálogo carregado."""
    if not isinstance(dados.get("projetos"), list):
        raise CatalogError("catálogo sem lista 'projetos'")
    ids = [p.get("id") for p in dados["projetos"]]
    if len(ids) != len(set(ids)):
        raise CatalogError("ids de projeto duplicados")
    for projeto in dados["projetos"]:
        validar_projeto(projeto)


def carregar_catalogo(caminho: Path | str = CATALOG_PATH) -> dict[str, Any]:
    """Lê e valida o arquivo JSON do catálogo."""
    with open(caminho, encoding="utf-8") as arquivo:
        dados = json.load(arquivo)
    validar_catalogo(dados)
    return dados


def campos_pendentes(projeto: dict[str, Any]) -> list[str]:
    """Campos de avaliação ainda não verificados, na ordem da §6."""
    return [
        campo
        for campo in CAMPOS_AVALIACAO
        if projeto["avaliacao"][campo]["status"] != STATUS_VERIFICADO
    ]


def status_incorporacao(projeto: dict[str, Any]) -> str:
    """Situação do projeto para incorporação. Nunca devolve 'recomendado' automaticamente.

    - ``bloqueado_sem_licenca``: licença não verificada; não pode ser recomendado.
    - ``avaliacao_incompleta``: licença ok, mas ainda há campos pendentes.
    - ``apto_para_revisao_humana``: tudo verificado; a decisão final continua humana.
    """
    if projeto["licenca"]["status"] != "verificada":
        return "bloqueado_sem_licenca"
    if campos_pendentes(projeto):
        return "avaliacao_incompleta"
    return "apto_para_revisao_humana"


def listar_por_categoria(categoria: str, catalogo: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Projetos de uma categoria, com os campos que ainda faltam avaliar.

    Categoria desconhecida levanta CatalogError.
    """
    if categoria not in CATEGORIAS:
        raise CatalogError(f"categoria desconhecida {categoria!r}")
    dados = catalogo if catalogo is not None else carregar_catalogo()
    return [
        {
            "id": p["id"],
            "nome": p["nome"],
            "pendentes": campos_pendentes(p),
            "situacao": status_incorporacao(p),
        }
        for p in dados["projetos"]
        if p["categoria"] == categoria
    ]
