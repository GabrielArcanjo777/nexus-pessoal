"""Testes do catálogo de projetos open source do NEXUS (agent/oss_catalog.py).

Garantias verificadas aqui:
- o arquivo docs/oss_catalog.json carrega e valida;
- campo de avaliação não avaliado aparece como pendente;
- projeto sem licença verificada não pode ser recomendado;
- categoria desconhecida é recusada.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from agent import oss_catalog as oc

PROJETOS_DO_PLANO = {"langgraph", "llamaindex", "langfuse", "deepeval", "playwright", "ollama", "n8n"}


def projeto_verificado(id: str = "exemplo") -> dict:
    """Projeto com licença e todos os campos verificados (fixture de teste)."""
    p = oc.novo_projeto(id, "Exemplo", "avaliacao", "https://example.invalid/x", "teste")
    p["licenca"] = {"spdx": "MIT", "status": "verificada", "nota": "fixture"}
    for campo in oc.CAMPOS_AVALIACAO:
        p["avaliacao"][campo] = {"status": oc.STATUS_VERIFICADO, "nota": "fixture"}
    return p


class CatalogoRealTests(unittest.TestCase):
    def setUp(self):
        self.catalogo = oc.carregar_catalogo()

    def test_arquivo_json_carrega_e_valida(self):
        self.assertTrue(oc.CATALOG_PATH.is_file(), oc.CATALOG_PATH)
        with open(oc.CATALOG_PATH, encoding="utf-8") as f:
            bruto = json.load(f)
        oc.validar_catalogo(bruto)  # não deve levantar

    def test_contem_exatamente_os_projetos_citados_no_plano(self):
        ids = {p["id"] for p in self.catalogo["projetos"]}
        self.assertEqual(ids, PROJETOS_DO_PLANO)

    def test_nenhum_projeto_nasce_recomendado(self):
        for p in self.catalogo["projetos"]:
            self.assertEqual(p["decisao"], "pendente", p["id"])
            self.assertNotEqual(oc.status_incorporacao(p), "apto_para_revisao_humana", p["id"])

    def test_licencas_comecam_nao_verificadas(self):
        for p in self.catalogo["projetos"]:
            self.assertEqual(p["licenca"]["status"], "nao_verificada", p["id"])
            self.assertIsNone(p["licenca"]["spdx"], p["id"])

    def test_todos_os_campos_de_avaliacao_comecam_pendentes(self):
        for p in self.catalogo["projetos"]:
            self.assertEqual(set(p["avaliacao"]), set(oc.CAMPOS_AVALIACAO), p["id"])
            for campo, entrada in p["avaliacao"].items():
                self.assertEqual(entrada["status"], oc.STATUS_PENDENTE, f"{p['id']}.{campo}")
            self.assertEqual(oc.campos_pendentes(p), list(oc.CAMPOS_AVALIACAO), p["id"])


class CamposPendentesTests(unittest.TestCase):
    def test_campo_nao_avaliado_aparece_como_pendente(self):
        p = projeto_verificado()
        p["avaliacao"]["desempenho"] = {"status": oc.STATUS_PENDENTE, "nota": None}
        self.assertEqual(oc.campos_pendentes(p), ["desempenho"])

    def test_campo_verificado_sai_da_lista_de_pendentes(self):
        p = projeto_verificado()
        self.assertEqual(oc.campos_pendentes(p), [])


class RecomendacaoTests(unittest.TestCase):
    def test_projeto_sem_licenca_verificada_nao_e_recomendado(self):
        p = projeto_verificado()
        p["licenca"] = {"spdx": None, "status": "nao_verificada", "nota": None}
        self.assertEqual(oc.status_incorporacao(p), "bloqueado_sem_licenca")
        p["decisao"] = "recomendado"
        with self.assertRaises(oc.CatalogError):
            oc.validar_projeto(p)

    def test_sem_licenca_bloqueia_mesmo_com_avaliacao_completa(self):
        p = projeto_verificado()
        p["licenca"]["status"] = "nao_verificada"
        p["licenca"]["spdx"] = None
        self.assertEqual(oc.status_incorporacao(p), "bloqueado_sem_licenca")

    def test_licenca_verificada_sem_avaliacao_completa_fica_incompleta(self):
        p = projeto_verificado()
        p["avaliacao"]["seguranca"] = {"status": oc.STATUS_PENDENTE, "nota": None}
        self.assertEqual(oc.status_incorporacao(p), "avaliacao_incompleta")

    def test_tudo_verificado_vai_so_para_revisao_humana(self):
        p = projeto_verificado()
        self.assertEqual(oc.status_incorporacao(p), "apto_para_revisao_humana")
        p["decisao"] = "recomendado"
        oc.validar_projeto(p)  # com licença verificada, aceita

    def test_licenca_verificada_exige_spdx(self):
        p = projeto_verificado()
        p["licenca"]["spdx"] = None
        with self.assertRaises(oc.CatalogError):
            oc.validar_projeto(p)


class CategoriaTests(unittest.TestCase):
    def setUp(self):
        self.catalogo = oc.carregar_catalogo()

    def test_lista_projetos_da_categoria_com_pendentes(self):
        itens = oc.listar_por_categoria("observabilidade", self.catalogo)
        self.assertEqual([i["id"] for i in itens], ["langfuse"])
        self.assertEqual(itens[0]["pendentes"], list(oc.CAMPOS_AVALIACAO))
        self.assertEqual(itens[0]["situacao"], "bloqueado_sem_licenca")

    def test_categoria_com_projeto_lista_o_projeto(self):
        self.assertEqual([i["id"] for i in oc.listar_por_categoria("indexacao_rag", self.catalogo)], ["llamaindex"])

    def test_categoria_sem_projetos_retorna_lista_vazia(self):
        catalogo_vazio = {"projetos": []}
        self.assertEqual(oc.listar_por_categoria("avaliacao", catalogo_vazio), [])

    def test_categoria_desconhecida_e_recusada_na_consulta(self):
        with self.assertRaises(oc.CatalogError):
            oc.listar_por_categoria("categoria_inventada", self.catalogo)

    def test_categoria_desconhecida_e_recusada_na_validacao(self):
        p = projeto_verificado()
        p["categoria"] = "categoria_inventada"
        with self.assertRaises(oc.CatalogError):
            oc.validar_projeto(p)


class ValidacaoEstruturaTests(unittest.TestCase):
    def test_ids_duplicados_sao_recusados(self):
        dados = {"projetos": [projeto_verificado("a"), projeto_verificado("a")]}
        with self.assertRaises(oc.CatalogError):
            oc.validar_catalogo(dados)

    def test_campo_de_avaliacao_faltando_e_recusado(self):
        p = projeto_verificado()
        del p["avaliacao"]["comunidade"]
        with self.assertRaises(oc.CatalogError):
            oc.validar_projeto(p)

    def test_status_de_avaliacao_invalido_e_recusado(self):
        p = projeto_verificado()
        p["avaliacao"]["relevancia"]["status"] = "talvez"
        with self.assertRaises(oc.CatalogError):
            oc.validar_projeto(p)

    def test_arquivo_invalido_em_disco_e_recusado(self):
        ruim = copy.deepcopy({"projetos": [projeto_verificado()]})
        ruim["projetos"][0]["categoria"] = "nao_existe"
        with tempfile.TemporaryDirectory() as tmp:
            caminho = Path(tmp) / "catalogo.json"
            caminho.write_text(json.dumps(ruim), encoding="utf-8")
            with self.assertRaises(oc.CatalogError):
                oc.carregar_catalogo(caminho)


if __name__ == "__main__":
    unittest.main()
