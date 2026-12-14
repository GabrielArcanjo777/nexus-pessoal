"""Outcome Benchmark — qualidade de entregas por critérios com verificação objetiva.

Para cada tipo de entrega (dashboard, script, software) há uma lista de critérios.
Cada critério declara o método pelo qual é verificado:

- ``validador``: checa estrutura ou sintaxe dos artefatos (sem executá-los).
- ``linter``: regras estáticas de política sobre o código (via ``ast``).
- ``comparacao_objetiva``: compara valor esperado com valor observado.
- ``relatorio_externo``: a entrega traz um relatório de testes já produzido por
  outro runner. Este módulo só confere o conteúdo. Não reproduz a execução, então
  o resultado é ``relatado_nao_reproduzido`` e **não conta como aprovado**.
  Só vira ``teste_automatizado`` quando uma etapa executar o runner de verdade.
- ``revisao_humana``: não é verificável aqui; fica pendente.

Regras que este módulo garante:

- **Nenhum código de usuário ou de terceiros é executado.** Os verificadores
  leem dados e usam ``ast.parse`` (que só constrói a árvore sintática). Não há
  import dinâmico, ``exec``, ``eval``, subprocesso nem chamada de rede.
- **Não há chamada a modelo para julgar.** Confiança declarada por modelo é
  ignorada: não entra no resultado nem conta como verificação.
- **Critério sem método, sem verificador ou com verificador incompatível fica
  ``nao_verificado``** e nunca conta como aprovado.
- **Falha de um critério não interrompe os demais.** Cada um é avaliado isolado.
- **Tipo desconhecido é recusado** com ``TipoDesconhecido``.

Limitações declaradas: o relatório de testes e a saída observada são fornecidos
pelo chamador — este módulo confere o que recebe, não reexecuta nada. A
política de código é um linter de padrões óbvios, não uma análise de segurança
completa. Revisão humana ainda não tem registro integrado: critérios desse
método permanecem pendentes. Relatório de testes fornecido pela entrega é
evidência relatada, não verificação local.
"""
from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

# ----------------------------------------------------------------- erros e tipos
class TipoDesconhecido(ValueError):
    """Tipo de entrega fora do conjunto suportado. Recusado, não adivinhado."""


class EvidenciaAusente(Exception):
    """Falta o dado necessário para verificar um critério. Vira ``nao_verificado``."""


METODO_TESTE = "teste_automatizado"
METODO_VALIDADOR = "validador"
METODO_LINTER = "linter"
METODO_COMPARACAO = "comparacao_objetiva"
METODO_RELATORIO_EXTERNO = "relatorio_externo"
METODO_REVISAO_HUMANA = "revisao_humana"
METODOS = (METODO_TESTE, METODO_VALIDADOR, METODO_LINTER, METODO_COMPARACAO,
           METODO_RELATORIO_EXTERNO, METODO_REVISAO_HUMANA)
#: Métodos que este módulo consegue verificar localmente. Relatório externo e
#: revisão humana ficam fora: não são reproduzidos aqui.
METODOS_AUTOMATIZADOS = frozenset({METODO_VALIDADOR, METODO_LINTER, METODO_COMPARACAO})

APROVADO = "aprovado"
REPROVADO = "reprovado"
ERRO = "erro"
NAO_VERIFICADO = "nao_verificado"
PENDENTE_REVISAO_HUMANA = "pendente_revisao_humana"
RELATADO_NAO_REPRODUZIDO = "relatado_nao_reproduzido"

# Resultado geral: só ``aprovado`` conta como aprovação.
GERAL_APROVADO = "aprovado"
GERAL_REPROVADO = "reprovado"
GERAL_INCOMPLETO = "incompleto"


@dataclass(frozen=True, slots=True)
class Criterio:
    id: str
    descricao: str
    metodo: str | None
    verificador: str | None = None


@dataclass(frozen=True, slots=True)
class Verificador:
    metodo: str
    funcao: Callable[[Mapping[str, Any]], tuple[bool, str]]


# ----------------------------------------------------------------- utilitários
def _exigir(entrega: Mapping[str, Any], chave: str) -> Any:
    valor = entrega.get(chave)
    if valor is None:
        raise EvidenciaAusente(f"falta o dado '{chave}'")
    return valor


def _fontes(entrega: Mapping[str, Any]) -> dict[str, str]:
    """Código-fonte da entrega: ``fontes`` (software) ou ``codigo`` (script)."""
    if entrega.get("fontes") is not None:
        fontes = entrega["fontes"]
        if not isinstance(fontes, Mapping) or not fontes:
            raise EvidenciaAusente("'fontes' precisa ser um dicionário não vazio")
        for nome, codigo in fontes.items():
            if not isinstance(codigo, str):
                raise TypeError(f"fonte '{nome}' não é texto")
        return {str(nome): codigo for nome, codigo in fontes.items()}
    if entrega.get("codigo") is not None:
        if not isinstance(entrega["codigo"], str):
            raise TypeError("'codigo' não é texto")
        return {"codigo": entrega["codigo"]}
    raise EvidenciaAusente("falta o dado 'codigo' ou 'fontes'")


def _nome_chamada(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return ""


# ------------------------------------------------------------------- dashboard
def _verificar_especificacao_dashboard(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    spec = _exigir(entrega, "especificacao")
    if not isinstance(spec, Mapping):
        return False, "a especificação não é um dicionário"
    faltando = [campo for campo in ("titulo", "fonte", "metricas") if not spec.get(campo)]
    if faltando:
        return False, f"campos obrigatórios ausentes: {', '.join(faltando)}"
    metricas = spec["metricas"]
    if not isinstance(metricas, list):
        return False, "'metricas' precisa ser uma lista"
    sem_unidade = [
        str(i) for i, m in enumerate(metricas)
        if not isinstance(m, Mapping) or not m.get("nome") or not m.get("unidade")
    ]
    if sem_unidade:
        return False, f"métricas sem nome ou unidade (índices): {', '.join(sem_unidade)}"
    return True, f"{len(metricas)} métrica(s) com nome e unidade"


def _verificar_valores_dashboard(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    esperado = _exigir(entrega, "valores_esperados")
    exibido = _exigir(entrega, "valores_exibidos")
    if not isinstance(esperado, Mapping) or not isinstance(exibido, Mapping):
        raise TypeError("valores esperados e exibidos precisam ser dicionários")
    divergentes = sorted(str(k) for k in set(esperado) | set(exibido) if esperado.get(k) != exibido.get(k))
    if divergentes:
        return False, f"valores divergentes: {', '.join(divergentes)}"
    return True, f"{len(esperado)} valor(es) exibido(s) iguais ao esperado"


# ---------------------------------------------------------- testes e código
def _verificar_relatorio_testes(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    """Confere um relatório já produzido pelo runner. Não executa testes aqui."""
    relatorio = _exigir(entrega, "relatorio_testes")
    if not isinstance(relatorio, Mapping):
        raise TypeError("'relatorio_testes' precisa ser um dicionário")
    total, falhas, erros = (relatorio.get(k) for k in ("total", "falhas", "erros"))
    if any(v is None for v in (total, falhas, erros)):
        raise EvidenciaAusente("o relatório precisa conter 'total', 'falhas' e 'erros'")
    if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in (total, falhas, erros)):
        raise TypeError("contagens do relatório precisam ser inteiros não negativos")
    if total == 0:
        return False, "nenhum teste foi executado"
    if falhas or erros:
        return False, f"{falhas} falha(s) e {erros} erro(s) em {total} teste(s)"
    return True, f"{total} teste(s), 0 falhas, 0 erros (relatório fornecido)"


def _verificar_sintaxe(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    erros = []
    fontes = _fontes(entrega)
    for nome, codigo in fontes.items():
        try:
            ast.parse(codigo, filename=nome)  # só constrói a árvore; não executa
        except SyntaxError as erro:
            erros.append(f"{nome}:{erro.lineno}: {erro.msg}")
    if erros:
        return False, "; ".join(erros)
    return True, f"sintaxe Python válida em {len(fontes)} fonte(s)"


#: Política de código: chamadas de execução dinâmica ou de shell e ``except`` sem tipo.
_CHAMADAS_PROIBIDAS = frozenset({
    "eval", "exec", "compile", "__import__",
    "os.system", "os.popen", "subprocess.run", "subprocess.call", "subprocess.Popen",
})


def _verificar_politica_codigo(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    achados: list[str] = []
    fontes = _fontes(entrega)
    for nome, codigo in fontes.items():
        try:
            arvore = ast.parse(codigo, filename=nome)
        except SyntaxError as erro:
            return False, f"{nome}:{erro.lineno}: não é Python válido ({erro.msg})"
        for no in ast.walk(arvore):
            if isinstance(no, ast.Call):
                alvo = _nome_chamada(no.func)
                if alvo in _CHAMADAS_PROIBIDAS:
                    achados.append(f"{nome}:{no.lineno}: chamada proibida '{alvo}'")
            elif isinstance(no, ast.ExceptHandler) and no.type is None:
                achados.append(f"{nome}:{no.lineno}: 'except' sem tipo")
    if achados:
        return False, "; ".join(achados)
    return True, f"nenhum padrão proibido em {len(fontes)} fonte(s)"


def _normalizar_saida(texto: str) -> str:
    return "\n".join(linha.rstrip() for linha in texto.strip().splitlines())


def _verificar_saida(entrega: Mapping[str, Any]) -> tuple[bool, str]:
    esperada = _exigir(entrega, "saida_esperada")
    observada = _exigir(entrega, "saida_observada")
    if not isinstance(esperada, str) or not isinstance(observada, str):
        raise TypeError("saídas precisam ser texto")
    if _normalizar_saida(esperada) == _normalizar_saida(observada):
        return True, "saída observada igual à esperada (espaços no fim das linhas ignorados)"
    return False, "saída observada diferente da esperada"


# ------------------------------------------------------------------ registros
#: Verificadores disponíveis. Só estes são chamados; o nome vem do critério.
VERIFICADORES: dict[str, Verificador] = {
    "dashboard_especificacao": Verificador(METODO_VALIDADOR, _verificar_especificacao_dashboard),
    "dashboard_valores": Verificador(METODO_COMPARACAO, _verificar_valores_dashboard),
    "relatorio_testes": Verificador(METODO_RELATORIO_EXTERNO, _verificar_relatorio_testes),
    "sintaxe_fontes": Verificador(METODO_VALIDADOR, _verificar_sintaxe),
    "politica_codigo": Verificador(METODO_LINTER, _verificar_politica_codigo),
    "saida_comparada": Verificador(METODO_COMPARACAO, _verificar_saida),
}

#: Critérios por tipo de entrega.
CRITERIOS: dict[str, tuple[Criterio, ...]] = {
    "dashboard": (
        Criterio("db_especificacao", "Especificação tem título, fonte e métricas com unidade", METODO_VALIDADOR, "dashboard_especificacao"),
        Criterio("db_valores", "Valores exibidos são iguais aos valores esperados da fonte", METODO_COMPARACAO, "dashboard_valores"),
        Criterio("db_testes", "Relatório de testes do cálculo das métricas indica zero falhas (não reproduzido aqui)", METODO_RELATORIO_EXTERNO, "relatorio_testes"),
        Criterio("db_acessibilidade", "Layout, contraste e teclado revisados por uma pessoa", METODO_REVISAO_HUMANA),
    ),
    "script": (
        Criterio("sc_sintaxe", "Código é Python sintaticamente válido", METODO_VALIDADOR, "sintaxe_fontes"),
        Criterio("sc_politica", "Sem execução dinâmica, chamada de shell ou 'except' sem tipo", METODO_LINTER, "politica_codigo"),
        Criterio("sc_saida", "Saída para a entrada de exemplo é igual à esperada", METODO_COMPARACAO, "saida_comparada"),
        Criterio("sc_testes", "Relatório de testes do script indica zero falhas (não reproduzido aqui)", METODO_RELATORIO_EXTERNO, "relatorio_testes"),
        Criterio("sc_efeitos", "Efeitos colaterais (arquivos, rede, banco) revisados por uma pessoa", METODO_REVISAO_HUMANA),
    ),
    "software": (
        Criterio("sw_sintaxe", "Todos os módulos são Python sintaticamente válidos", METODO_VALIDADOR, "sintaxe_fontes"),
        Criterio("sw_politica", "Sem execução dinâmica, chamada de shell ou 'except' sem tipo", METODO_LINTER, "politica_codigo"),
        Criterio("sw_testes", "Relatório da suíte indica zero falhas e zero erros (não reproduzido aqui)", METODO_RELATORIO_EXTERNO, "relatorio_testes"),
        Criterio("sw_saida", "Saída do contrato de exemplo é igual à esperada", METODO_COMPARACAO, "saida_comparada"),
        Criterio("sw_seguranca", "Revisão de segurança e permissões feita por uma pessoa", METODO_REVISAO_HUMANA),
    ),
}

TIPOS_SUPORTADOS = tuple(CRITERIOS)


# ------------------------------------------------------------------- API
def _criterios_do_tipo(tipo: str) -> tuple[Criterio, ...]:
    if not isinstance(tipo, str) or tipo not in CRITERIOS:
        raise TipoDesconhecido(f"tipo de entrega desconhecido: {tipo!r}; aceitos: {', '.join(TIPOS_SUPORTADOS)}")
    return CRITERIOS[tipo]


def _tem_verificador_compativel(criterio: Criterio) -> bool:
    verificador = VERIFICADORES.get(criterio.verificador or "")
    return verificador is not None and verificador.metodo == criterio.metodo


def _verificavel_localmente(criterio: Criterio) -> bool:
    """Só métodos reproduzidos aqui. Relatório externo nunca entra."""
    return criterio.metodo in METODOS_AUTOMATIZADOS and _tem_verificador_compativel(criterio)


def listar_criterios(tipo: str) -> list[dict[str, Any]]:
    """Critérios do tipo, marcando quais já podem ser verificados localmente."""
    return [
        {
            "id": c.id,
            "descricao": c.descricao,
            "metodo": c.metodo,
            "verificavel_localmente": _verificavel_localmente(c),
        }
        for c in _criterios_do_tipo(tipo)
    ]


def _avaliar_criterio(criterio: Criterio, entrega: Mapping[str, Any]) -> dict[str, Any]:
    resultado = {"id": criterio.id, "descricao": criterio.descricao, "metodo": criterio.metodo}

    if criterio.metodo not in METODOS:
        return {**resultado, "status": NAO_VERIFICADO, "detalhe": "critério sem método de verificação declarado"}
    if criterio.metodo == METODO_REVISAO_HUMANA:
        return {**resultado, "status": PENDENTE_REVISAO_HUMANA,
                "detalhe": "depende de revisão humana; não conta como verificado"}
    if not _tem_verificador_compativel(criterio):
        return {**resultado, "status": NAO_VERIFICADO,
                "detalhe": "sem verificador local compatível com o método declarado"}

    verificador = VERIFICADORES[criterio.verificador]
    try:
        ok, detalhe = verificador.funcao(entrega)
    except EvidenciaAusente as falta:
        return {**resultado, "status": NAO_VERIFICADO, "detalhe": str(falta)}
    except Exception as erro:  # isolado: não derruba os demais critérios
        return {**resultado, "status": ERRO, "detalhe": f"{type(erro).__name__}: {erro}"}
    if criterio.metodo == METODO_RELATORIO_EXTERNO:
        if not ok:
            return {**resultado, "status": REPROVADO, "detalhe": detalhe}
        # Relatório fornecido pela própria entrega: não é verificação local.
        return {**resultado, "status": RELATADO_NAO_REPRODUZIDO,
                "detalhe": f"{detalhe}; evidência relatada, não reproduzida aqui"}
    return {**resultado, "status": APROVADO if ok else REPROVADO, "detalhe": detalhe}


def avaliar_entrega(tipo: str, entrega: Mapping[str, Any],
                    criterios: tuple[Criterio, ...] | list[Criterio] | None = None) -> dict[str, Any]:
    """Avalia a entrega pelos critérios do tipo (ou pelos informados).

    O resultado depende só dos critérios e das evidências. Campos como
    ``confianca`` ou ``verificado_pelo_modelo`` dentro de ``entrega`` são ignorados.
    """
    conjunto = _criterios_do_tipo(tipo) if criterios is None else tuple(criterios)
    if not isinstance(entrega, Mapping):
        raise TypeError("a entrega precisa ser um dicionário de evidências")

    resultados = [_avaliar_criterio(c, entrega) for c in conjunto]
    status_criterios = {r["status"] for r in resultados}

    if status_criterios & {REPROVADO, ERRO}:
        geral = GERAL_REPROVADO
    elif resultados and status_criterios == {APROVADO}:
        geral = GERAL_APROVADO
    else:
        geral = GERAL_INCOMPLETO

    return {
        "tipo": tipo,
        "resultado": geral,
        "aprovado": geral == GERAL_APROVADO,
        "criterios": resultados,
        "nao_verificados": [r["id"] for r in resultados if r["status"] == NAO_VERIFICADO],
        "pendentes_revisao_humana": [r["id"] for r in resultados if r["status"] == PENDENTE_REVISAO_HUMANA],
        "relatados_nao_reproduzidos": [r["id"] for r in resultados if r["status"] == RELATADO_NAO_REPRODUZIDO],
    }
