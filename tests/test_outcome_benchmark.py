"""Testes do Outcome Benchmark. Determinísticos, sem rede e sem execução de código de usuário."""
import ast
import builtins
import unittest
from pathlib import Path
from unittest import mock

from agent import outcome_benchmark as ob
from agent.outcome_benchmark import (
    APROVADO, ERRO, GERAL_INCOMPLETO, GERAL_REPROVADO, NAO_VERIFICADO,
    RELATADO_NAO_REPRODUZIDO,
    PENDENTE_REVISAO_HUMANA, REPROVADO, Criterio, TipoDesconhecido, Verificador,
    avaliar_entrega, listar_criterios,
)

ENTREGA_SCRIPT_OK = {
    "codigo": "def soma(a, b):\n    return a + b\n\nprint(soma(1, 2))\n",
    "saida_esperada": "3\n",
    "saida_observada": "3   \n",
    "relatorio_testes": {"total": 4, "falhas": 0, "erros": 0},
}

ENTREGA_SOFTWARE_OK = {
    "fontes": {"app/core.py": "def f():\n    return 1\n", "app/util.py": "X = 2\n"},
    "relatorio_testes": {"total": 10, "falhas": 0, "erros": 0},
    "saida_esperada": "ok",
    "saida_observada": "ok",
}

ENTREGA_DASHBOARD_OK = {
    "especificacao": {"titulo": "Vendas", "fonte": "planilha_v1",
                      "metricas": [{"nome": "receita", "unidade": "BRL"}]},
    "valores_esperados": {"receita": 1200.5},
    "valores_exibidos": {"receita": 1200.5},
    "relatorio_testes": {"total": 3, "falhas": 0, "erros": 0},
}


def _por_id(resultado):
    return {c["id"]: c for c in resultado["criterios"]}


class CriterioSemMetodoTests(unittest.TestCase):
    def test_criterio_sem_metodo_nao_conta_como_aprovado(self):
        criterios = [Criterio("c1", "sem método", None)]
        resultado = avaliar_entrega("script", {"codigo": "x = 1\n"}, criterios=criterios)
        self.assertEqual(_por_id(resultado)["c1"]["status"], NAO_VERIFICADO)
        self.assertEqual(resultado["nao_verificados"], ["c1"])
        self.assertFalse(resultado["aprovado"])
        self.assertEqual(resultado["resultado"], GERAL_INCOMPLETO)

    def test_metodo_sem_verificador_fica_nao_verificado(self):
        criterios = [Criterio("c1", "método sem verificador", ob.METODO_VALIDADOR, None)]
        resultado = avaliar_entrega("script", {}, criterios=criterios)
        self.assertEqual(resultado["criterios"][0]["status"], NAO_VERIFICADO)
        self.assertFalse(resultado["aprovado"])

    def test_verificador_de_outro_metodo_nao_vale(self):
        # Um linter registrado não pode ser usado como "validador" para aprovar.
        criterios = [Criterio("c1", "método divergente", ob.METODO_VALIDADOR, "politica_codigo")]
        resultado = avaliar_entrega("script", {"codigo": "x = 1\n"}, criterios=criterios)
        self.assertEqual(resultado["criterios"][0]["status"], NAO_VERIFICADO)
        self.assertFalse(resultado["aprovado"])

    def test_nenhum_criterio_nao_aprova_entrega(self):
        resultado = avaliar_entrega("script", ENTREGA_SCRIPT_OK, criterios=[])
        self.assertFalse(resultado["aprovado"])
        self.assertEqual(resultado["resultado"], GERAL_INCOMPLETO)


class ConfiancaDeclaradaTests(unittest.TestCase):
    def test_confianca_declarada_nao_altera_resultado(self):
        base = dict(ENTREGA_SCRIPT_OK)
        com_confianca_zero = {**base, "confianca": 0.0, "verificado_pelo_modelo": True}
        com_confianca_um = {**base, "confianca": 1.0, "verificado_pelo_modelo": False}
        sem_nada = dict(base)
        r0 = avaliar_entrega("script", com_confianca_zero)
        r1 = avaliar_entrega("script", com_confianca_um)
        r2 = avaliar_entrega("script", sem_nada)
        self.assertEqual(r0, r1)
        self.assertEqual(r1, r2)

    def test_confianca_alta_nao_aprova_entrega_com_teste_falho(self):
        entrega = {**ENTREGA_SCRIPT_OK, "relatorio_testes": {"total": 4, "falhas": 1, "erros": 0},
                   "confianca": 1.0, "verificado_pelo_modelo": True}
        resultado = avaliar_entrega("script", entrega)
        self.assertEqual(_por_id(resultado)["sc_testes"]["status"], REPROVADO)
        self.assertEqual(resultado["resultado"], GERAL_REPROVADO)

    def test_confianca_nao_substitui_evidencia_ausente(self):
        entrega = {"codigo": "x = 1\n", "confianca": 1.0, "verificado_pelo_modelo": True}
        resultado = avaliar_entrega("script", entrega)
        self.assertEqual(_por_id(resultado)["sc_testes"]["status"], NAO_VERIFICADO)
        self.assertEqual(_por_id(resultado)["sc_saida"]["status"], NAO_VERIFICADO)
        self.assertFalse(resultado["aprovado"])


class TipoDesconhecidoTests(unittest.TestCase):
    def test_tipo_desconhecido_e_recusado(self):
        with self.assertRaises(TipoDesconhecido):
            avaliar_entrega("planilha", ENTREGA_SCRIPT_OK)
        with self.assertRaises(TipoDesconhecido):
            listar_criterios("planilha")

    def test_tipo_nao_textual_e_recusado(self):
        with self.assertRaises(TipoDesconhecido):
            avaliar_entrega(None, {})  # type: ignore[arg-type]

    def test_entrega_que_nao_e_dicionario_e_recusada(self):
        with self.assertRaises(TypeError):
            avaliar_entrega("script", "x = 1")  # type: ignore[arg-type]


class FalhaIsoladaTests(unittest.TestCase):
    def test_falha_de_um_criterio_nao_reinicia_os_outros(self):
        def quebra(_entrega):
            raise RuntimeError("bug no verificador")

        registro = dict(ob.VERIFICADORES)
        registro["quebrado"] = Verificador(ob.METODO_VALIDADOR, quebra)
        criterios = [
            Criterio("a", "primeiro", ob.METODO_VALIDADOR, "sintaxe_fontes"),
            Criterio("b", "quebrado", ob.METODO_VALIDADOR, "quebrado"),
            Criterio("c", "terceiro", ob.METODO_COMPARACAO, "saida_comparada"),
        ]
        with mock.patch.dict(ob.VERIFICADORES, registro, clear=True):
            resultado = avaliar_entrega("script", ENTREGA_SCRIPT_OK, criterios=criterios)
        por_id = _por_id(resultado)
        self.assertEqual(por_id["a"]["status"], APROVADO)
        self.assertEqual(por_id["b"]["status"], ERRO)
        self.assertIn("RuntimeError", por_id["b"]["detalhe"])
        self.assertEqual(por_id["c"]["status"], APROVADO)
        self.assertEqual(resultado["resultado"], GERAL_REPROVADO)

    def test_evidencia_ausente_em_um_criterio_nao_afeta_outro(self):
        entrega = {"codigo": "x = 1\n", "saida_esperada": "a", "saida_observada": "a"}
        resultado = avaliar_entrega("script", entrega)
        por_id = _por_id(resultado)
        self.assertEqual(por_id["sc_sintaxe"]["status"], APROVADO)
        self.assertEqual(por_id["sc_saida"]["status"], APROVADO)
        self.assertEqual(por_id["sc_testes"]["status"], NAO_VERIFICADO)


class ScriptTests(unittest.TestCase):
    def test_script_sintaxe_invalida_reprova(self):
        resultado = avaliar_entrega("script", {**ENTREGA_SCRIPT_OK, "codigo": "def f(:\n"})
        self.assertEqual(_por_id(resultado)["sc_sintaxe"]["status"], REPROVADO)

    def test_script_com_eval_reprova_politica(self):
        resultado = avaliar_entrega("script", {**ENTREGA_SCRIPT_OK, "codigo": "eval(input())\n"})
        self.assertEqual(_por_id(resultado)["sc_politica"]["status"], REPROVADO)
        self.assertIn("eval", _por_id(resultado)["sc_politica"]["detalhe"])

    def test_except_sem_tipo_reprova_politica(self):
        codigo = "try:\n    pass\nexcept:\n    pass\n"
        resultado = avaliar_entrega("script", {**ENTREGA_SCRIPT_OK, "codigo": codigo})
        self.assertEqual(_por_id(resultado)["sc_politica"]["status"], REPROVADO)

    def test_saida_diferente_reprova(self):
        resultado = avaliar_entrega("script", {**ENTREGA_SCRIPT_OK, "saida_observada": "4\n"})
        self.assertEqual(_por_id(resultado)["sc_saida"]["status"], REPROVADO)

    def test_script_sem_efeitos_revisados_fica_pendente(self):
        resultado = avaliar_entrega("script", ENTREGA_SCRIPT_OK)
        self.assertEqual(_por_id(resultado)["sc_efeitos"]["status"], PENDENTE_REVISAO_HUMANA)
        self.assertEqual(resultado["pendentes_revisao_humana"], ["sc_efeitos"])
        self.assertFalse(resultado["aprovado"])
        self.assertEqual(resultado["resultado"], GERAL_INCOMPLETO)

    def test_script_com_todas_evidencias_automatizadas_so_fica_pendente_na_revisao(self):
        resultado = avaliar_entrega("script", ENTREGA_SCRIPT_OK)
        automatizados = [c for c in resultado["criterios"] if c["metodo"] in ob.METODOS_AUTOMATIZADOS]
        self.assertTrue(automatizados)
        self.assertTrue(all(c["status"] == APROVADO for c in automatizados))


class SoftwareTests(unittest.TestCase):
    def test_software_com_evidencias_automatizadas_fica_incompleto_pela_revisao_humana(self):
        resultado = avaliar_entrega("software", ENTREGA_SOFTWARE_OK)
        self.assertEqual(resultado["pendentes_revisao_humana"], ["sw_seguranca"])
        self.assertEqual(resultado["resultado"], GERAL_INCOMPLETO)
        self.assertFalse(resultado["aprovado"])

    def test_software_com_teste_falho_reprova(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "relatorio_testes": {"total": 10, "falhas": 0, "erros": 2}}
        resultado = avaliar_entrega("software", entrega)
        self.assertEqual(_por_id(resultado)["sw_testes"]["status"], REPROVADO)
        self.assertEqual(resultado["resultado"], GERAL_REPROVADO)

    def test_relatorio_sem_testes_executados_reprova(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "relatorio_testes": {"total": 0, "falhas": 0, "erros": 0}}
        self.assertEqual(_por_id(avaliar_entrega("software", entrega))["sw_testes"]["status"], REPROVADO)

    def test_relatorio_incompleto_fica_nao_verificado(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "relatorio_testes": {"total": 10}}
        self.assertEqual(_por_id(avaliar_entrega("software", entrega))["sw_testes"]["status"], NAO_VERIFICADO)

    def test_relatorio_com_contagem_invalida_fica_erro(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "relatorio_testes": {"total": "dez", "falhas": 0, "erros": 0}}
        self.assertEqual(_por_id(avaliar_entrega("software", entrega))["sw_testes"]["status"], ERRO)

    def test_modulo_com_sintaxe_invalida_reprova(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "fontes": {"a.py": "x = (\n", "b.py": "y = 1\n"}}
        resultado = avaliar_entrega("software", entrega)
        por_id = _por_id(resultado)
        self.assertEqual(por_id["sw_sintaxe"]["status"], REPROVADO)
        self.assertIn("a.py", por_id["sw_sintaxe"]["detalhe"])
        self.assertEqual(por_id["sw_testes"]["status"], RELATADO_NAO_REPRODUZIDO)

    def test_fontes_vazias_ficam_nao_verificadas(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "fontes": {}}
        self.assertEqual(_por_id(avaliar_entrega("software", entrega))["sw_sintaxe"]["status"], NAO_VERIFICADO)

    def test_fonte_nao_textual_fica_erro_isolado(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "fontes": {"a.py": 123}}
        por_id = _por_id(avaliar_entrega("software", entrega))
        self.assertEqual(por_id["sw_sintaxe"]["status"], ERRO)
        self.assertEqual(por_id["sw_testes"]["status"], RELATADO_NAO_REPRODUZIDO)


class DashboardTests(unittest.TestCase):
    def test_dashboard_completo_fica_pendente_so_na_acessibilidade(self):
        resultado = avaliar_entrega("dashboard", ENTREGA_DASHBOARD_OK)
        self.assertEqual(resultado["pendentes_revisao_humana"], ["db_acessibilidade"])
        por_id = _por_id(resultado)
        for id_ in ("db_especificacao", "db_valores"):
            self.assertEqual(por_id[id_]["status"], APROVADO, id_)
        self.assertEqual(por_id["db_testes"]["status"], RELATADO_NAO_REPRODUZIDO)

    def test_valor_exibido_divergente_reprova(self):
        entrega = {**ENTREGA_DASHBOARD_OK, "valores_exibidos": {"receita": 1200.0}}
        resultado = avaliar_entrega("dashboard", entrega)
        self.assertEqual(_por_id(resultado)["db_valores"]["status"], REPROVADO)
        self.assertIn("receita", _por_id(resultado)["db_valores"]["detalhe"])
        self.assertEqual(resultado["resultado"], GERAL_REPROVADO)

    def test_metrica_sem_unidade_reprova_especificacao(self):
        entrega = {**ENTREGA_DASHBOARD_OK,
                   "especificacao": {"titulo": "V", "fonte": "f", "metricas": [{"nome": "receita"}]}}
        self.assertEqual(_por_id(avaliar_entrega("dashboard", entrega))["db_especificacao"]["status"], REPROVADO)

    def test_especificacao_sem_fonte_reprova(self):
        entrega = {**ENTREGA_DASHBOARD_OK,
                   "especificacao": {"titulo": "V", "metricas": [{"nome": "r", "unidade": "BRL"}]}}
        resultado = avaliar_entrega("dashboard", entrega)
        self.assertEqual(_por_id(resultado)["db_especificacao"]["status"], REPROVADO)
        self.assertIn("fonte", _por_id(resultado)["db_especificacao"]["detalhe"])

    def test_dashboard_sem_valores_fica_nao_verificado(self):
        entrega = {k: v for k, v in ENTREGA_DASHBOARD_OK.items() if not k.startswith("valores")}
        self.assertEqual(_por_id(avaliar_entrega("dashboard", entrega))["db_valores"]["status"], NAO_VERIFICADO)


class RelatorioExternoTests(unittest.TestCase):
    def test_relatorio_fornecido_nao_e_verificado_localmente(self):
        for tipo, id_ in (("dashboard", "db_testes"), ("script", "sc_testes"), ("software", "sw_testes")):
            criterio = next(c for c in listar_criterios(tipo) if c["id"] == id_)
            self.assertEqual(criterio["metodo"], ob.METODO_RELATORIO_EXTERNO, id_)
            self.assertFalse(criterio["verificavel_localmente"], id_)

    def test_relatorio_completo_nao_aprova_entrega(self):
        resultado = avaliar_entrega("software", {
            **ENTREGA_SOFTWARE_OK,
            "fontes": {"a.py": "x = 1\n"},
            "saida_esperada": "ok", "saida_observada": "ok",
        })
        por_id = _por_id(resultado)
        self.assertEqual(por_id["sw_testes"]["status"], RELATADO_NAO_REPRODUZIDO)
        self.assertEqual(resultado["relatados_nao_reproduzidos"], ["sw_testes"])
        self.assertFalse(resultado["aprovado"])
        self.assertEqual(resultado["resultado"], GERAL_INCOMPLETO)

    def test_script_com_todas_as_evidencias_locais_nao_aprova_sem_revisao_e_relatorio(self):
        resultado = avaliar_entrega("script", ENTREGA_SCRIPT_OK)
        self.assertFalse(resultado["aprovado"])
        self.assertIn("sc_testes", resultado["relatados_nao_reproduzidos"])

    def test_relatorio_com_falhas_continua_reprovando(self):
        entrega = {**ENTREGA_SOFTWARE_OK, "relatorio_testes": {"total": 5, "falhas": 1, "erros": 0}}
        por_id = _por_id(avaliar_entrega("software", entrega))
        self.assertEqual(por_id["sw_testes"]["status"], REPROVADO)


class CatalogoTests(unittest.TestCase):
    def test_listar_criterios_marca_verificaveis_localmente(self):
        criterios = listar_criterios("software")
        self.assertEqual(len(criterios), len(ob.CRITERIOS["software"]))
        for c in criterios:
            esperado = c["metodo"] in ob.METODOS_AUTOMATIZADOS
            self.assertEqual(c["verificavel_localmente"], esperado, c["id"])

    def test_cada_tipo_tem_criterios_e_metodo_declarado(self):
        for tipo in ("dashboard", "script", "software"):
            criterios = listar_criterios(tipo)
            self.assertTrue(criterios, tipo)
            for c in criterios:
                self.assertIn(c["metodo"], ob.METODOS, c["id"])

    def test_todo_criterio_automatizado_tem_verificador_compativel(self):
        for tipo, criterios in ob.CRITERIOS.items():
            for c in criterios:
                if c.metodo in ob.METODOS_AUTOMATIZADOS:
                    self.assertIsNotNone(c.verificador, c.id)
                    self.assertIn(c.verificador, ob.VERIFICADORES, c.id)
                    self.assertEqual(ob.VERIFICADORES[c.verificador].metodo, c.metodo, c.id)
                    self.assertTrue(any(x["id"] == c.id and x["verificavel_localmente"]
                                        for x in listar_criterios(tipo)), c.id)

    def test_ids_de_criterio_sao_unicos_por_tipo(self):
        for tipo, criterios in ob.CRITERIOS.items():
            ids = [c.id for c in criterios]
            self.assertEqual(len(ids), len(set(ids)), tipo)


class SegurancaDoModuloTests(unittest.TestCase):
    CAMINHO = Path(ob.__file__)

    def test_modulo_nao_importa_execucao_processo_ou_rede(self):
        proibidos = {"subprocess", "socket", "urllib", "http", "requests", "importlib", "runpy",
                     "ctypes", "multiprocessing", "asyncio", "shutil", "os"}
        arvore = ast.parse(self.CAMINHO.read_text(encoding="utf-8"))
        importados = set()
        for no in ast.walk(arvore):
            if isinstance(no, ast.Import):
                importados.update(a.name.split(".")[0] for a in no.names)
            elif isinstance(no, ast.ImportFrom) and no.module:
                importados.add(no.module.split(".")[0])
        self.assertFalse(importados & proibidos, importados & proibidos)

    def test_avaliacao_nao_executa_nem_avalia_codigo(self):
        codigo = "import os\nos.system('echo bad')\n"
        with mock.patch.object(builtins, "exec", side_effect=AssertionError("exec chamado")), \
                mock.patch.object(builtins, "eval", side_effect=AssertionError("eval chamado")):
            resultado = avaliar_entrega("script", {**ENTREGA_SCRIPT_OK, "codigo": codigo})
        self.assertEqual(_por_id(resultado)["sc_politica"]["status"], REPROVADO)


if __name__ == "__main__":
    unittest.main()
