"""Testes do Model Registry (NEXUS, plano v1.2, seção 3.12).

Nenhum teste faz chamada de rede. Os catálogos usados aqui são dados de teste,
não modelos reais: nenhum identificador de provedor é verificado.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent.model_registry import (AVAILABLE, DEFAULT_CATALOG_PATH, STALE_AFTER_DAYS, UNKNOWN,
                                  CatalogError, load_catalog, parse_catalog, parse_entry)

AGORA = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
HOJE = AGORA.date().isoformat()


def dias_atras(dias: int) -> str:
    return (AGORA.date() - timedelta(days=dias)).isoformat()


def modelo_completo(**extra):
    base = {
        "provider": "provedor-teste",
        "model_id": "modelo-teste-1",
        "context_window": 8000,
        "tools": True,
        "streaming": False,
        "multimodal": ["image"],
        "pricing": {"input_per_mtok": 1.5, "output_per_mtok": 6, "currency": "USD"},
        "limitations": ["sem acesso a arquivos"],
        "availability": AVAILABLE,
        "source": "https://exemplo.invalid/doc-do-provedor",
        "verified_at": HOJE,
    }
    base.update(extra)
    return base


class FieldNormalisationTests(unittest.TestCase):
    def test_campo_ausente_vira_desconhecido(self):
        entry = parse_entry({"provider": "provedor-teste", "model_id": "so-identidade"}, AGORA)
        self.assertEqual(entry.context_window, UNKNOWN)
        self.assertEqual(entry.tools, UNKNOWN)
        self.assertEqual(entry.streaming, UNKNOWN)
        self.assertEqual(entry.multimodal, UNKNOWN)
        self.assertEqual(entry.limitations, UNKNOWN)
        self.assertEqual(entry.availability, UNKNOWN)
        self.assertEqual(entry.source, UNKNOWN)
        self.assertEqual(entry.verified_at, UNKNOWN)
        self.assertEqual(entry.pricing, {"input_per_mtok": UNKNOWN, "output_per_mtok": UNKNOWN,
                                         "currency": UNKNOWN})

    def test_valor_invalido_nunca_vira_zero_nem_palpite(self):
        entry = parse_entry(modelo_completo(
            context_window=0,
            tools="sim",
            streaming=None,
            multimodal="imagem",
            pricing={"input_per_mtok": True, "output_per_mtok": -3, "currency": ""},
        ), AGORA)
        self.assertEqual(entry.context_window, UNKNOWN)
        self.assertEqual(entry.tools, UNKNOWN)
        self.assertEqual(entry.streaming, UNKNOWN)
        self.assertEqual(entry.multimodal, UNKNOWN)
        self.assertEqual(entry.pricing["input_per_mtok"], UNKNOWN)
        self.assertEqual(entry.pricing["output_per_mtok"], UNKNOWN)
        self.assertEqual(entry.pricing["currency"], UNKNOWN)

    def test_valores_medidos_sao_preservados(self):
        entry = parse_entry(modelo_completo(), AGORA)
        self.assertEqual(entry.context_window, 8000)
        self.assertIs(entry.tools, True)
        self.assertIs(entry.streaming, False)
        self.assertEqual(entry.multimodal, ["image"])
        self.assertEqual(entry.pricing["input_per_mtok"], 1.5)
        self.assertEqual(entry.pricing["output_per_mtok"], 6)

    def test_identificador_exato_nao_e_normalizado_alem_de_espacos(self):
        entry = parse_entry(modelo_completo(model_id="  Modelo-Teste-1  "), AGORA)
        self.assertEqual(entry.model_id, "Modelo-Teste-1")

    def test_identidade_ausente_levanta_erro(self):
        with self.assertRaises(ValueError):
            parse_entry({"provider": "provedor-teste", "model_id": "   "}, AGORA)

    def test_data_futura_e_desconhecida(self):
        entry = parse_entry(modelo_completo(verified_at="2027-01-01"), AGORA)
        self.assertEqual(entry.verified_at, UNKNOWN)
        self.assertEqual(entry.freshness(AGORA), "desconhecida")

    def test_data_invalida_e_desconhecida(self):
        entry = parse_entry(modelo_completo(verified_at="ontem"), AGORA)
        self.assertEqual(entry.verified_at, UNKNOWN)


class SourceAndFreshnessTests(unittest.TestCase):
    def test_modelo_sem_fonte_nao_e_recomendado(self):
        raw = modelo_completo()
        del raw["source"]
        entry = parse_entry(raw, AGORA)
        recomendavel, motivos = entry.recommendation(AGORA)
        self.assertFalse(recomendavel)
        self.assertIn("sem fonte", motivos)

    def test_modelo_com_fonte_recente_e_disponivel_e_recomendado(self):
        recomendavel, motivos = parse_entry(modelo_completo(), AGORA).recommendation(AGORA)
        self.assertTrue(recomendavel)
        self.assertEqual(motivos, [])

    def test_dado_com_mais_de_90_dias_e_antigo(self):
        entry = parse_entry(modelo_completo(verified_at=dias_atras(STALE_AFTER_DAYS + 1)), AGORA)
        self.assertEqual(entry.freshness(AGORA), "antiga")
        recomendavel, motivos = entry.recommendation(AGORA)
        self.assertFalse(recomendavel)
        self.assertTrue(any("antigo" in motivo for motivo in motivos))

    def test_exatamente_90_dias_ainda_e_atual(self):
        entry = parse_entry(modelo_completo(verified_at=dias_atras(STALE_AFTER_DAYS)), AGORA)
        self.assertEqual(entry.freshness(AGORA), "atual")

    def test_dado_antigo_aparece_sinalizado_na_saida(self):
        entry = parse_entry(modelo_completo(verified_at=dias_atras(120)), AGORA)
        saida = entry.to_dict(AGORA)
        self.assertEqual(saida["freshness"], "antiga")
        self.assertFalse(saida["recommendable"])

    def test_data_desconhecida_bloqueia_recomendacao(self):
        raw = modelo_completo()
        del raw["verified_at"]
        recomendavel, motivos = parse_entry(raw, AGORA).recommendation(AGORA)
        self.assertFalse(recomendavel)
        self.assertIn("data de verificação desconhecida", motivos)

    def test_indisponivel_ou_nao_confirmado_nao_e_recomendado(self):
        for valor in ("indisponivel", None):
            with self.subTest(availability=valor):
                raw = modelo_completo(availability=valor)
                recomendavel, _ = parse_entry(raw, AGORA).recommendation(AGORA)
                self.assertFalse(recomendavel)

    def test_provedor_ausente_impede_recomendacao(self):
        raw = modelo_completo()
        del raw["provider"]
        entry = parse_entry(raw, AGORA)
        self.assertEqual(entry.provider, UNKNOWN)
        self.assertFalse(entry.recommendation(AGORA)[0])


class CatalogTests(unittest.TestCase):
    def test_catalogo_distribuido_comeca_vazio(self):
        catalogo = load_catalog(DEFAULT_CATALOG_PATH, AGORA)
        self.assertEqual(catalogo.entries, [])
        self.assertEqual(catalogo.errors, [])

    def test_catalogo_carregado_de_arquivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "catalogo.json"
            arquivo.write_text(json.dumps({"models": [modelo_completo()]}), encoding="utf-8")
            catalogo = load_catalog(arquivo, AGORA)
        self.assertEqual(len(catalogo.entries), 1)
        self.assertIsNotNone(catalogo.get("provedor-teste", "modelo-teste-1"))
        self.assertIsNone(catalogo.get("provedor-teste", "outro"))

    def test_item_sem_identidade_e_ignorado_com_registro(self):
        catalogo = parse_catalog({"models": [{"provider": "p"}, modelo_completo()]}, AGORA)
        self.assertEqual(len(catalogo.entries), 1)
        self.assertEqual(len(catalogo.errors), 1)

    def test_duplicado_mantem_o_primeiro(self):
        primeiro = modelo_completo(context_window=1000)
        segundo = modelo_completo(context_window=9999)
        catalogo = parse_catalog({"models": [primeiro, segundo]}, AGORA)
        self.assertEqual(len(catalogo.entries), 1)
        self.assertEqual(catalogo.entries[0].context_window, 1000)
        self.assertEqual(len(catalogo.errors), 1)

    def test_recomendaveis_excluem_sem_fonte_e_antigos(self):
        sem_fonte = modelo_completo(model_id="a")
        del sem_fonte["source"]
        antigo = modelo_completo(model_id="b", verified_at=dias_atras(200))
        bom = modelo_completo(model_id="c")
        catalogo = parse_catalog({"models": [sem_fonte, antigo, bom]}, AGORA)
        self.assertEqual([e.model_id for e in catalogo.recommendable(AGORA)], ["c"])

    def test_nenhum_modelo_fixo_no_codigo(self):
        catalogo = parse_catalog({"models": []}, AGORA)
        self.assertEqual(catalogo.recommendable(AGORA), [])

    def test_saida_nunca_contem_none_nem_zero_inventado(self):
        saida = parse_entry({"provider": "p", "model_id": "m"}, AGORA).to_dict(AGORA)
        nao_booleanos = [valor for valor in saida.values() if not isinstance(valor, bool)]
        self.assertNotIn(None, nao_booleanos)
        self.assertNotIn(0, nao_booleanos)
        self.assertEqual(saida["recommendation_blockers"][0], "sem fonte")

    def test_json_malformado_levanta_erro_claro(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "ruim.json"
            arquivo.write_text("{não é json", encoding="utf-8")
            with self.assertRaises(CatalogError):
                load_catalog(arquivo, AGORA)

    def test_estrutura_sem_lista_models_levanta_erro(self):
        with self.assertRaises(CatalogError):
            parse_catalog(["lista", "solta"], AGORA)
        with self.assertRaises(CatalogError):
            parse_catalog({"models": "nao-e-lista"}, AGORA)

    def test_arquivo_inexistente_levanta_erro(self):
        with self.assertRaises(CatalogError):
            load_catalog(Path(tempfile.gettempdir()) / "nao-existe-model-registry.json", AGORA)


if __name__ == "__main__":
    unittest.main()
