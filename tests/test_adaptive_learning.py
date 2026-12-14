"""Etapa 5B.7 — Adaptive Learning.

O NEXUS aprende com os resultados reais dos projetos do usuário, sem transformar
pouca evidência em falsa certeza. Estes testes fixam as regras invioláveis da
etapa. O avaliador de resultados (branch feat/outcome-benchmark) NÃO é importado:
usamos um dublê que cumpre a interface ``OutcomeLike`` esperada.
"""
import json
import unittest
import tempfile
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from agent.adaptive_learning import (
    INSUFFICIENT,
    MIN_SAMPLES_FLOOR,
    AdaptiveLearning,
    Evaluation,
    ExecutionRecord,
    InMemoryHistory,
    SQLiteHistoryBackend,
    evaluation_from_outcome,
)


def rec(n: int, *, model: str = "claude-opus-5-5", category: str = "codigo",
        domain: str = "backend", project: str = "proj-a", method: str = "automated_test",
        score: float = 1.0, passed: Optional[bool] = True, cost: Optional[float] = 0.10,
        satisfaction: Optional[int] = 4, day: int = 1, evaluator: str = "unittest",
        corrections=(), late_errors=()) -> ExecutionRecord:
    return ExecutionRecord(
        execution_id=f"exec-{model}-{project}-{n}",
        timestamp=f"2026-11-{day:02d}T10:00:00+00:00",
        project_id=project,
        model_id=model,
        task_category=category,
        task_domain=domain,
        complexity="media",
        strategy="direta",
        skills_used=("test-driven-development",),
        tools_used=("Read", "Edit"),
        effort="medium",
        tokens_estimated=1000,
        tokens_actual=1200,
        duration_seconds=30.0,
        cost_usd=cost,
        evaluation=Evaluation(method=method, score=score, passed=passed, evaluator=evaluator),
        corrections_needed=tuple(corrections),
        late_errors=tuple(late_errors),
        user_satisfaction=satisfaction,
    )


def learner(min_samples: int = 10) -> AdaptiveLearning:
    return AdaptiveLearning(InMemoryHistory(), min_samples=min_samples)


class SQLiteHistoryBackendTests(unittest.TestCase):
    def test_persiste_e_reconstroi_avaliacao_e_tuplas_apos_reabrir(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nexus.sqlite3"
            backend = SQLiteHistoryBackend(path)
            original = rec(1, corrections=("ajuste de teste",), late_errors=("erro tardio",))
            backend.append(original)

            reopened = SQLiteHistoryBackend(path)
            rows = reopened.records()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0], original)
            self.assertIsInstance(rows[0].evaluation, Evaluation)
            self.assertIsInstance(rows[0].skills_used, tuple)

    def test_replace_e_delete_sao_persistentes_e_confirmaveis(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nexus.sqlite3"
            backend = SQLiteHistoryBackend(path)
            original = rec(1)
            backend.append(original)
            updated = ExecutionRecord(**{
                **original.__dict__,
                "late_errors": ("regressao reproduzida",),
            })
            backend.replace(updated)
            self.assertEqual(SQLiteHistoryBackend(path).records()[0], updated)
            self.assertEqual(backend.delete([original.execution_id]), 1)
            self.assertEqual(SQLiteHistoryBackend(path).records(), [])
            self.assertEqual(backend.delete([]), 0)

    def test_replace_inexistente_nao_finge_atualizacao(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = SQLiteHistoryBackend(Path(directory) / "nexus.sqlite3")
            with self.assertRaises(KeyError):
                backend.replace(rec(1))




class AmostraMinimaTest(unittest.TestCase):
    def test_duas_execucoes_com_minimo_dez_e_sem_historico_suficiente(self):
        al = learner(10)
        al.record(rec(1))
        al.record(rec(2))
        s = al.summarize()[("codigo", "claude-opus-5-5")]
        self.assertEqual(s.performance.status, INSUFFICIENT)
        self.assertIsNone(s.performance.success_rate)
        self.assertIsNone(s.performance.mean_score)
        self.assertIn("sem histórico suficiente", s.performance.message)

    def test_comparacao_abaixo_do_minimo_nunca_afirma_melhor(self):
        al = learner(10)
        for i in range(2):
            al.record(rec(i, model="modelo-a", score=1.0))
            al.record(rec(i, model="modelo-b", score=0.0, passed=False))
        cmp = al.compare("codigo", "modelo-a", "modelo-b")
        self.assertEqual(cmp.status, INSUFFICIENT)
        self.assertIsNone(cmp.better)
        self.assertNotIn("melhor", cmp.message.replace("nunca afirma que um modelo é melhor", ""))

    def test_comparacao_com_amostra_suficiente_mostra_diferenca_com_base(self):
        al = learner(3)
        for i in range(3):
            al.record(rec(i, model="modelo-a", score=1.0))
            al.record(rec(i, model="modelo-b", score=0.5, passed=False))
        cmp = al.compare("codigo", "modelo-a", "modelo-b")
        self.assertEqual(cmp.status, "ok")
        self.assertEqual(cmp.better, "modelo-a")
        self.assertEqual(cmp.base_a.runs, 3)
        self.assertEqual(cmp.base_b.runs, 3)

    def test_uma_unica_experiencia_nunca_vira_regra(self):
        self.assertGreaterEqual(MIN_SAMPLES_FLOOR, 2)
        with self.assertRaises(ValueError):
            AdaptiveLearning(InMemoryHistory(), min_samples=1)

    def test_amostra_suficiente_produz_metricas(self):
        al = learner(3)
        for i in range(3):
            al.record(rec(i, score=0.5 + 0.25 * (i % 2), passed=i != 0))
        s = al.summarize()[("codigo", "claude-opus-5-5")]
        self.assertEqual(s.performance.status, "ok")
        self.assertAlmostEqual(s.performance.success_rate, 2 / 3)


class IdentidadeDoModeloTest(unittest.TestCase):
    def test_modelo_renomeado_nao_herda_historico(self):
        al = learner(3)
        for i in range(5):
            al.record(rec(i, model="claude-opus-5-5"))
        al.record(rec(1, model="claude-opus-5-6"))
        resumo = al.summarize()
        self.assertEqual(resumo[("codigo", "claude-opus-5-5")].base.runs, 5)
        novo = resumo[("codigo", "claude-opus-5-6")]
        self.assertEqual(novo.base.runs, 1)
        self.assertEqual(novo.performance.status, INSUFFICIENT)

    def test_identificador_nao_e_normalizado(self):
        al = learner(2)
        al.record(rec(1, model="Claude-Opus-5-5"))
        al.record(rec(2, model="claude-opus-5-5"))
        self.assertEqual(len(al.summarize()), 2)


class BaseSempreTest(unittest.TestCase):
    def test_estatistica_sempre_traz_a_base(self):
        al = learner(2)
        al.record(rec(1, day=3, method="automated_test"))
        al.record(rec(2, day=7, method="human_review", evaluator="revisor"))
        al.record(rec(3, day=9, method="model_judge", evaluator="model:claude-haiku-5-5"))
        for s in (al.summarize()[("codigo", "claude-opus-5-5")],):
            self.assertEqual(s.base.runs, 3)
            self.assertEqual(s.base.period_start, "2026-11-03T10:00:00+00:00")
            self.assertEqual(s.base.period_end, "2026-11-09T10:00:00+00:00")
            self.assertEqual(dict(s.base.evaluation_methods),
                             {"automated_test": 1, "human_review": 1, "model_judge": 1})
            for bloco in (s.performance, s.model_judged, s.user_preference, s.cost):
                self.assertIsNotNone(bloco.base)
                self.assertGreaterEqual(bloco.base.runs, 0)
                self.assertTrue(bloco.base.evaluation_methods is not None)
            d = s.to_dict()
            self.assertIn("base", d)
            self.assertIn("base", d["performance"])

    def test_base_vazia_ainda_e_informada(self):
        al = learner(10)
        al.record(rec(1, method="model_judge", evaluator="model:x"))
        s = al.summarize()[("codigo", "claude-opus-5-5")]
        self.assertEqual(s.performance.base.runs, 0)
        self.assertEqual(s.performance.status, INSUFFICIENT)


class CustoDesconhecidoTest(unittest.TestCase):
    def test_custo_desconhecido_nao_entra_na_media_como_zero(self):
        al = learner(2)
        al.record(rec(1, cost=0.30))
        al.record(rec(2, cost=0.10))
        al.record(rec(3, cost=None))
        c = al.summarize()[("codigo", "claude-opus-5-5")].cost
        self.assertAlmostEqual(c.mean_usd, 0.20)
        self.assertEqual(c.known, 2)
        self.assertEqual(c.unknown, 1)

    def test_custo_todo_desconhecido_nao_vira_zero(self):
        al = learner(2)
        al.record(rec(1, cost=None))
        al.record(rec(2, cost=None))
        c = al.summarize()[("codigo", "claude-opus-5-5")].cost
        self.assertIsNone(c.mean_usd)
        self.assertEqual(c.status, INSUFFICIENT)

    def test_custo_negativo_e_rejeitado(self):
        with self.assertRaises(ValueError):
            rec(1, cost=-1.0)


class ControleDoUsuarioTest(unittest.TestCase):
    def test_desligar_coleta_impede_registro(self):
        al = learner(2)
        al.disable_collection()
        res = al.record(rec(1))
        self.assertFalse(res.accepted)
        self.assertEqual(al.history.records(), [])
        self.assertEqual(al.summarize(), {})
        al.enable_collection()
        self.assertTrue(al.record(rec(2)).accepted)
        self.assertEqual(len(al.history.records()), 1)

    def test_coleta_desligada_nao_aceita_erro_tardio(self):
        al = learner(2)
        al.record(rec(1))
        al.disable_collection()
        self.assertFalse(al.report_late_error("exec-claude-opus-5-5-proj-a-1", "quebrou").accepted)
        self.assertEqual(al.history.records()[0].late_errors, ())

    def test_apagar_remove_de_fato(self):
        al = learner(2)
        for i in range(3):
            al.record(rec(i))
        al.record(rec(9, project="proj-b"))
        removed = al.forget(project_id="proj-a")
        self.assertEqual(removed, 3)
        restantes = al.history.records()
        self.assertEqual([r.project_id for r in restantes], ["proj-b"])
        self.assertNotIn("proj-a", json.dumps(al.export()))
        self.assertEqual(al.forget(), 1)
        self.assertEqual(al.history.records(), [])
        self.assertEqual(al.summarize(), {})

    def test_apagar_falha_alto_se_backend_nao_remove(self):
        class BackendQueMente(InMemoryHistory):
            def delete(self, ids):
                return len(ids)  # finge que apagou

        al = AdaptiveLearning(BackendQueMente(), min_samples=2)
        al.record(rec(1))
        with self.assertRaises(RuntimeError):
            al.forget()

    def test_exportar_historico(self):
        al = learner(2)
        al.record(rec(1, cost=None, corrections=("ajustar import",)))
        dump = al.export()
        texto = json.dumps(dump, ensure_ascii=False)
        self.assertEqual(dump["records"][0]["cost_usd"], None)
        self.assertIn("ajustar import", texto)
        self.assertEqual(dump["format"], "nexus.adaptive_learning.v1")

    def test_erro_descoberto_depois(self):
        al = learner(2)
        al.record(rec(1))
        self.assertTrue(al.report_late_error("exec-claude-opus-5-5-proj-a-1", "regressão em prod").accepted)
        self.assertEqual(al.history.records()[0].late_errors, ("regressão em prod",))


class AvaliacaoPorModeloTest(unittest.TestCase):
    def test_avaliacao_por_modelo_nao_conta_como_objetiva(self):
        al = learner(3)
        for i in range(10):
            al.record(rec(i, method="model_judge", evaluator="model:claude-haiku-5-5", score=1.0))
        s = al.summarize()[("codigo", "claude-opus-5-5")]
        self.assertEqual(s.performance.base.runs, 0)
        self.assertEqual(s.performance.status, INSUFFICIENT)
        self.assertEqual(s.model_judged.kind, "indicio")
        self.assertEqual(s.model_judged.base.runs, 10)
        self.assertIn("indício", s.model_judged.message)
        cmp_ = al.compare("codigo", "claude-opus-5-5", "outro")
        self.assertIsNone(cmp_.better)

    def test_avaliacao_por_modelo_marcada(self):
        e = Evaluation(method="model_judge", score=0.9, passed=True, evaluator="model:x")
        self.assertFalse(e.is_measurement)
        self.assertEqual(e.kind, "indicio")
        self.assertTrue(Evaluation(method="automated_test", score=1.0, passed=True, evaluator="t").is_measurement)

    def test_metodo_desconhecido_e_rejeitado(self):
        with self.assertRaises(ValueError):
            Evaluation(method="achismo", score=1.0, passed=True, evaluator="x")

    def test_duble_do_outcome_benchmark(self):
        @dataclass
        class OutcomeDouble:
            method: str
            score: float
            passed: Optional[bool]
            evaluator: str

        e = evaluation_from_outcome(OutcomeDouble("benchmark", 0.8, True, "bench-v1"))
        self.assertTrue(e.is_measurement)
        e2 = evaluation_from_outcome(OutcomeDouble("model_judge", 0.8, True, "model:y"))
        self.assertFalse(e2.is_measurement)


class SeparacaoDeSinaisTest(unittest.TestCase):
    def test_preferencia_projeto_e_desempenho_nao_se_misturam(self):
        al = learner(2)
        al.record(rec(1, project="proj-a", score=1.0, satisfaction=1))
        al.record(rec(2, project="proj-a", score=1.0, satisfaction=1))
        al.record(rec(3, project="proj-b", score=0.0, passed=False, satisfaction=5))
        al.record(rec(4, project="proj-b", score=0.0, passed=False, satisfaction=5))
        s = al.summarize()[("codigo", "claude-opus-5-5")]
        # desempenho geral: só avaliação
        self.assertAlmostEqual(s.performance.success_rate, 0.5)
        # preferência do usuário: só satisfação
        self.assertAlmostEqual(s.user_preference.mean_satisfaction, 3.0)
        self.assertEqual(s.user_preference.kind, "preferencia_usuario")
        self.assertEqual(s.performance.kind, "desempenho_ferramenta")
        # característica de projeto: separada por projeto
        por_projeto = al.summarize_project("proj-a")[("codigo", "claude-opus-5-5")]
        self.assertEqual(por_projeto.kind, "caracteristica_projeto")
        self.assertAlmostEqual(por_projeto.performance.success_rate, 1.0)
        self.assertEqual(por_projeto.base.runs, 2)

    def test_entre_projetos_so_metricas_agregadas(self):
        al = learner(2)
        al.record(rec(1, project="segredo-cliente-x", corrections=("trocar senha do banco",),
                      late_errors=("vazou token",)))
        al.record(rec(2, project="outro-projeto"))
        agg = al.cross_project_aggregate()
        texto = json.dumps(agg, ensure_ascii=False)
        for proibido in ("segredo-cliente-x", "outro-projeto", "trocar senha", "vazou token", "exec-"):
            self.assertNotIn(proibido, texto)
        linha = agg["categories"][0]
        self.assertEqual(linha["projects"], 2)
        self.assertEqual(linha["corrections_count"], 1)
        self.assertEqual(linha["late_errors_count"], 1)
        self.assertIn("base", linha)


class ValidacaoTest(unittest.TestCase):
    def test_satisfacao_fora_da_escala(self):
        with self.assertRaises(ValueError):
            rec(1, satisfaction=9)

    def test_modelo_vazio(self):
        with self.assertRaises(ValueError):
            rec(1, model="  ")

    def test_execucao_duplicada_rejeitada(self):
        al = learner(2)
        al.record(rec(1))
        self.assertFalse(al.record(rec(1)).accepted)
        self.assertEqual(len(al.history.records()), 1)


if __name__ == "__main__":
    unittest.main()
