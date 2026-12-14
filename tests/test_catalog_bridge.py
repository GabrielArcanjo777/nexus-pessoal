"""Ponte entre o catálogo de modelos real e o Smart Model Router.

Revisão de integração: com um modelo verificado, disponível e recomendável no
catálogo, o router respondia "nenhum modelo disponível", porque os nomes de campo
não batiam e o catálogo não declarava capacidades.
"""
import unittest
from datetime import datetime, timedelta, timezone

from agent.model_registry import parse_catalog
from agent.model_router import ModelRouter, profile_from_goal

AGORA = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)


def _modelo(model_id, **extra):
    base = {"provider": "prov", "model_id": model_id, "context_window": 200000,
            "capabilities": ["coding", "reasoning"], "tools": True,
            "pricing": {"input_per_mtok": 3.0, "output_per_mtok": 15.0, "currency": "USD"},
            "availability": "disponivel", "source": "https://exemplo/doc",
            "verified_at": AGORA.date().isoformat()}
    base.update(extra)
    return base


def _router(*modelos):
    from agent.catalog_bridge import RegistryCatalog
    return ModelRouter(RegistryCatalog(parse_catalog({"models": list(modelos)}, AGORA), now=AGORA))


class CatalogBridgeTests(unittest.TestCase):
    def test_modelo_verificado_e_recomendado_pelo_router(self):
        rec = _router(_modelo("modelo-ok")).recommend(profile_from_goal("implementar uma API REST em Python"))
        self.assertEqual(rec.recommended, "modelo-ok")

    def test_modelo_com_dado_antigo_nao_e_oferecido(self):
        antigo = (AGORA - timedelta(days=400)).date().isoformat()
        rec = _router(_modelo("modelo-antigo", verified_at=antigo)).recommend(
            profile_from_goal("implementar uma API REST em Python"))
        self.assertIsNone(rec.recommended)

    def test_modelo_sem_fonte_nao_e_oferecido(self):
        rec = _router(_modelo("sem-fonte", source=None)).recommend(
            profile_from_goal("implementar uma API REST em Python"))
        self.assertIsNone(rec.recommended)

    def test_capacidades_nao_declaradas_continuam_desconhecidas(self):
        from agent.catalog_bridge import RegistryCatalog
        cat = RegistryCatalog(parse_catalog({"models": [_modelo("sem-caps", capabilities=None)]}, AGORA), now=AGORA)
        (entrada,) = list(cat.list_models())
        self.assertIsNone(entrada["capabilities"])

    def test_preco_desconhecido_nao_vira_zero(self):
        from agent.catalog_bridge import RegistryCatalog
        cat = RegistryCatalog(parse_catalog({"models": [_modelo("sem-preco", pricing=None)]}, AGORA), now=AGORA)
        (entrada,) = list(cat.list_models())
        self.assertIsNone(entrada["input_price_per_million"])
        self.assertIsNone(entrada["output_price_per_million"])

    def test_excluidos_trazem_o_motivo_do_catalogo(self):
        from agent.catalog_bridge import RegistryCatalog
        cat = RegistryCatalog(parse_catalog({"models": [_modelo("x", source=None)]}, AGORA), now=AGORA)
        self.assertIn("sem fonte", cat.excluded()["prov/x"])


if __name__ == "__main__":
    unittest.main()
