"""Testes do Smart Model Router (etapa 5B.5). Catálogo, histórico e domínio são dublês."""
from __future__ import annotations

import json
import unittest
from datetime import date

from agent.model_router import (
    BLOQUEADO_LIMITE_CUSTO, DEFAULT_STRATEGY, ECONOMICO, EQUILIBRADO, OK, PRECISA_CONFIRMACAO,
    QUALIDADE_MAXIMA, SEM_OPCAO_PARA_ESTRATEGIA, SEM_OPCOES, STRATEGIES, UNKNOWN, CatalogEntry,
    ModelCatalog, ModelRouter, PerformanceStats, TaskProfile, profile_from_goal,
)

TODAY = date(2026, 11, 29)


class FakeCatalog:
    def __init__(self, entries):
        self.entries = list(entries)

    def list_models(self):
        return list(self.entries)


class BrokenCatalog:
    def list_models(self):
        raise RuntimeError("registry offline")


class FakeHistory:
    def __init__(self, stats):
        self.stats = stats

    def stats_for(self, model_id, task_type):
        return self.stats.get(model_id)


class FakeDomain:
    def capabilities_for(self, domain):
        return {"juridico": ["writing", "reasoning"]}.get(domain)


def entry(model_id, *, level=3, price=(1.0, 2.0), available=True, window=200_000,
          caps=("coding", "reasoning", "writing"), reliability=None, latency=None,
          verified="2026-11-01"):
    return CatalogEntry(
        model_id=model_id, provider="fake", available=available, capabilities=frozenset(caps),
        capability_levels={c: level for c in caps} if level is not None else None,
        context_window=window,
        input_price_per_million=None if price is None else price[0],
        output_price_per_million=None if price is None else price[1],
        currency="USD", reliability=reliability, typical_latency_s=latency,
        source="dublê de teste", verified_at=verified)


def coding_task(**kw):
    base = dict(task_type="implementacao", complexity="complexa", coding=True,
                estimated_input_tokens=10_000, estimated_output_tokens=2_000)
    base.update(kw)
    return TaskProfile(**base)


def router(entries, **kw):
    return ModelRouter(FakeCatalog(entries), today=TODAY, **kw)


class EmptyAndBrokenCatalogTests(unittest.TestCase):
    def test_empty_catalog_produces_no_invented_recommendation(self):
        rec = router([]).recommend(coding_task())
        self.assertEqual(rec.status, SEM_OPCOES)
        self.assertIsNone(rec.recommended)
        self.assertEqual(rec.options, [])
        self.assertTrue(all(v is None for v in rec.by_strategy.values()))
        self.assertIn("vazio", rec.reason + " ".join(rec.basis))

    def test_failing_catalog_produces_no_invented_recommendation(self):
        rec = ModelRouter(BrokenCatalog(), today=TODAY).recommend(coding_task())
        self.assertEqual(rec.status, SEM_OPCOES)
        self.assertIsNone(rec.recommended)
        self.assertIn("registry offline", rec.reason)

    def test_fake_catalog_satisfies_protocol(self):
        self.assertIsInstance(FakeCatalog([]), ModelCatalog)

    def test_dict_entries_are_accepted_and_missing_id_is_ignored(self):
        rec = router([{"model_id": "d1", "available": True, "capabilities": ["coding"],
                       "context_window": 50_000}, {"available": True}]).recommend(coding_task())
        self.assertEqual([o.model_id for o in rec.options], ["d1"])
        self.assertTrue(any("sem model_id" in w for w in rec.warnings))


class AvailabilityTests(unittest.TestCase):
    def test_unavailable_model_is_never_recommended(self):
        best_but_off = entry("top", level=5, available=False)
        unknown_avail = entry("maybe", level=5, available=None)
        ok = entry("ok", level=2)
        for strategy in STRATEGIES:
            rec = router([best_but_off, unknown_avail, ok]).recommend(coding_task(), strategy)
            ids = [o.model_id for o in rec.options]
            self.assertNotIn("top", ids)
            self.assertNotIn("maybe", ids)
            self.assertNotEqual(rec.recommended, "top")
        self.assertIn("indisponível segundo o catálogo", rec.excluded["top"])
        self.assertIn("disponibilidade desconhecida no catálogo", rec.excluded["maybe"])

    def test_all_unavailable_gives_no_options(self):
        rec = router([entry("a", available=False)]).recommend(coding_task())
        self.assertEqual(rec.status, SEM_OPCOES)
        self.assertIsNone(rec.recommended)

    def test_missing_required_capability_or_small_window_excludes(self):
        no_code = entry("writer", caps=("writing",))
        tiny = entry("tiny", window=4_000)
        rec = router([no_code, tiny]).recommend(coding_task())
        self.assertEqual(rec.status, SEM_OPCOES)
        self.assertTrue(any("coding" in r for r in rec.excluded["writer"]))
        self.assertTrue(any("janela" in r for r in rec.excluded["tiny"]))


class UnknownIsNeverZeroTests(unittest.TestCase):
    def test_unknown_price_does_not_become_zero(self):
        rec = router([entry("noprice", price=None)]).recommend(coding_task())
        opt = rec.options[0]
        self.assertIsNone(opt.estimated_cost)
        self.assertEqual(opt.to_dict()["estimated_cost"], UNKNOWN)
        self.assertNotEqual(opt.to_dict()["estimated_cost"], 0)
        self.assertIsNone(rec.option("economica"))  # sem preço, nada é "o mais barato"

    def test_unknown_price_is_not_treated_as_cheapest(self):
        rec = router([entry("noprice", price=None, level=3), entry("priced", price=(5, 10), level=3)]
                     ).recommend(coding_task(), ECONOMICO)
        self.assertEqual(rec.recommended, "priced")

    def test_unknown_tokens_make_cost_unknown(self):
        rec = router([entry("a")]).recommend(coding_task(estimated_output_tokens=None))
        self.assertEqual(rec.options[0].to_dict()["estimated_cost"], UNKNOWN)

    def test_known_zero_price_is_kept_as_zero(self):
        rec = router([entry("local", price=(0.0, 0.0))]).recommend(coding_task())
        self.assertEqual(rec.options[0].estimated_cost, 0.0)

    def test_negative_price_is_invalid_not_zero(self):
        rec = router([entry("neg", price=(-1.0, 2.0))]).recommend(coding_task())
        self.assertIsNone(rec.options[0].estimated_cost)
        self.assertTrue(any("inválido" in w for w in rec.warnings))

    def test_output_is_json_serialisable_and_marks_unknowns(self):
        rec = router([entry("a", price=None, latency=None)]).recommend(coding_task())
        data = json.loads(json.dumps(rec.to_dict(), ensure_ascii=False))
        self.assertEqual(data["options"][0]["typical_latency_s"], UNKNOWN)


class StrategyTests(unittest.TestCase):
    def test_default_strategy_is_maximum_quality(self):
        self.assertEqual(DEFAULT_STRATEGY, QUALIDADE_MAXIMA)
        rec = router([entry("strong", level=5, price=(15, 75)), entry("cheap", level=2, price=(0.1, 0.2))]
                     ).recommend(coding_task())
        self.assertEqual(rec.strategy, QUALIDADE_MAXIMA)
        self.assertEqual(rec.recommended, "strong")
        self.assertEqual(set(rec.to_dict()["strategies"]), {QUALIDADE_MAXIMA, EQUILIBRADO, ECONOMICO})

    def test_three_distinct_options_when_catalog_supports_them(self):
        rec = router([entry("strong", level=5, reliability=0.95, price=(15, 75)),
                      entry("mid", level=5, reliability=0.85, price=(3, 15)),
                      entry("cheap", level=2, price=(0.1, 0.2))]).recommend(coding_task())
        self.assertEqual(len(rec.options), 3)
        self.assertEqual(rec.recommended, "strong")
        self.assertEqual(rec.by_strategy[ECONOMICO], "cheap")
        self.assertIn("perda relevante de qualidade estimada em relação à principal",
                      rec.option("economica").limitations)
        self.assertEqual(rec.by_strategy[EQUILIBRADO], "mid")

    def test_single_option_is_reported_not_padded(self):
        rec = router([entry("only")]).recommend(coding_task())
        self.assertEqual(len(rec.options), 1)
        self.assertEqual(set(rec.options[0].roles), {"principal", "equilibrada", "economica"})
        self.assertTrue(any("só há 1 opção" in w for w in rec.warnings))

    def test_strategy_without_basis_is_not_silently_swapped(self):
        rec = router([entry("a", price=None), entry("b", price=None)]).recommend(coding_task(), ECONOMICO)
        self.assertEqual(rec.status, SEM_OPCAO_PARA_ESTRATEGIA)
        self.assertIsNone(rec.recommended)

    def test_quality_tie_is_reported(self):
        rec = router([entry("x", level=4), entry("y", level=4)]).recommend(coding_task())
        self.assertTrue(any("empate" in w for w in rec.warnings))

    def test_unknown_strategy_is_rejected(self):
        with self.assertRaises(ValueError):
            router([entry("a")]).recommend(coding_task(), "o_mais_barato")

    def test_recommendation_always_has_reason_and_basis(self):
        rec = router([entry("a"), entry("b", level=4)]).recommend(coding_task())
        self.assertTrue(rec.reason)
        self.assertTrue(rec.basis)
        self.assertTrue(all(o.quality_basis for o in rec.options))
        self.assertTrue(rec.needs_human_choice)


class SuperiorityTests(unittest.TestCase):
    def test_without_samples_no_superiority_claim(self):
        rec = router([entry("a", level=5), entry("b", level=3, price=(0.1, 0.1))]).recommend(coding_task())
        self.assertFalse(rec.claims_superiority)
        self.assertIn("sem histórico suficiente", " ".join(rec.basis))
        self.assertNotIn("melhor desempenho", rec.reason)

    def test_insufficient_samples_are_not_used(self):
        hist = FakeHistory({"a": PerformanceStats(samples=3, mean_score=0.99),
                            "b": PerformanceStats(samples=3, mean_score=0.10)})
        rec = router([entry("a", level=3), entry("b", level=3, price=(0.1, 0.1))], history=hist
                     ).recommend(coding_task())
        self.assertFalse(rec.claims_superiority)
        self.assertTrue(any("histórico insuficiente (n=3" in b for b in rec.options[0].quality_basis))

    def test_sufficient_samples_for_all_options_allow_comparison(self):
        hist = FakeHistory({"a": PerformanceStats(samples=50, mean_score=0.9, source="eval local"),
                            "b": PerformanceStats(samples=40, mean_score=0.6)})
        rec = router([entry("a", level=3), entry("b", level=3, price=(0.1, 0.1))], history=hist
                     ).recommend(coding_task())
        self.assertTrue(rec.claims_superiority)
        self.assertEqual(rec.recommended, "a")

    def test_one_side_without_samples_blocks_the_claim(self):
        hist = FakeHistory({"a": PerformanceStats(samples=50, mean_score=0.9)})
        rec = router([entry("a", level=3), entry("b", level=3, price=(0.1, 0.1))], history=hist
                     ).recommend(coding_task())
        self.assertFalse(rec.claims_superiority)

    def test_no_quality_data_at_all_is_flagged(self):
        rec = router([entry("a", level=None), entry("b", level=None)]).recommend(coding_task())
        self.assertTrue(any("não tem base" in w for w in rec.warnings))
        self.assertFalse(rec.claims_superiority)


class CostLimitTests(unittest.TestCase):
    def test_cost_limit_blocks_instead_of_silent_downgrade(self):
        strong = entry("strong", level=5, price=(15, 75))     # ~0.30 para 10k/2k
        cheap = entry("cheap", level=2, price=(0.1, 0.2))
        rec = router([strong, cheap]).recommend(coding_task(max_cost=0.01))
        self.assertEqual(rec.status, BLOQUEADO_LIMITE_CUSTO)
        self.assertIsNone(rec.recommended)                    # não virou "cheap" sozinho
        self.assertIn("Não houve troca", rec.reason)
        self.assertIn("cheap", rec.reason)                    # oferecido, não escolhido
        self.assertIn("cheap", [o.model_id for o in rec.options])

    def test_economic_strategy_within_limit_is_ok_when_chosen_explicitly(self):
        rec = router([entry("strong", level=5, price=(15, 75)), entry("cheap", level=2, price=(0.1, 0.2))]
                     ).recommend(coding_task(max_cost=0.01), ECONOMICO)
        self.assertEqual(rec.status, OK)
        self.assertEqual(rec.recommended, "cheap")

    def test_unknown_cost_under_a_limit_needs_confirmation(self):
        rec = router([entry("noprice", price=None)]).recommend(coding_task(max_cost=1.0))
        self.assertEqual(rec.status, PRECISA_CONFIRMACAO)
        self.assertIsNone(rec.recommended)


class FailureTests(unittest.TestCase):
    def test_failure_never_switches_automatically(self):
        r = router([entry("strong", level=5), entry("cheap", level=2, price=(0.1, 0.1))])
        rec = r.recommend(coding_task())
        decision = r.on_failure(rec, "strong", "timeout")
        self.assertFalse(decision.automatic_switch)
        self.assertEqual(decision.action, "parar_e_perguntar")
        self.assertEqual(decision.alternatives, ["cheap"])


class ProfileAndContextTests(unittest.TestCase):
    def test_profile_from_goal_uses_classify_goal(self):
        p = profile_from_goal("corrigir o bug do parser", estimated_input_tokens=100)
        self.assertEqual(p.task_type, "correcao")
        self.assertTrue(p.coding)
        self.assertEqual(p.estimated_input_tokens, 100)
        with self.assertRaises(TypeError):
            profile_from_goal("x", inexistente=1)

    def test_unknown_complexity_uses_careful_treatment(self):
        self.assertEqual(TaskProfile(task_type="resumo").effective_complexity(), "complexa")

    def test_multimodal_requirement_filters(self):
        vis = entry("vis", caps=("multimodal", "reasoning"))
        txt = entry("txt", caps=("reasoning",))
        rec = router([vis, txt]).recommend(TaskProfile(task_type="diagnostico", multimodal=True,
                                                       estimated_input_tokens=1000, estimated_output_tokens=100))
        self.assertEqual([o.model_id for o in rec.options], ["vis"])

    def test_domain_advisor_adds_emphasis_and_missing_domain_is_reported(self):
        rec = router([entry("a")], domain_advisor=FakeDomain()).recommend(coding_task(domain="juridico"))
        self.assertIn("writing", rec.basis[0])
        rec2 = router([entry("a")]).recommend(coding_task(domain="medico"))
        self.assertTrue(any("sem orientação registrada" in w for w in rec2.warnings))

    def test_stale_catalog_data_is_flagged(self):
        rec = router([entry("old", verified="2025-01-01")]).recommend(coding_task())
        self.assertTrue(any("antigo" in w for w in rec.warnings))

    def test_latency_above_expected_is_a_limitation(self):
        rec = router([entry("slow", latency=30.0)]).recommend(coding_task(max_latency_s=5.0))
        self.assertTrue(any("latência" in l for l in rec.options[0].limitations))


if __name__ == "__main__":
    unittest.main()
