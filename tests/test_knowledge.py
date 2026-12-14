"""Testes do Knowledge Engine (Fase 5): indexação, RAG com citações e benchmark."""
import json
import tempfile
import unittest
from pathlib import Path

from agent.benchmark import Query, compare, load_queryset, run
from agent.context_core import ContextPort
from agent.knowledge import KnowledgeIndexer, UnauthorizedSource, rag_answer
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nRuntime local de memória em SQLite para o projeto Exemplo.\n\n"
    "## Responsabilidades\nLimites: não pode publicar nem apagar.\n\n"
    "## Requisitos\n### Critérios de aceite\n- [ ] A sincronização é idempotente.\n\n"
    "## Supervisão humana (HITL)\nAprovação humana para publicar.\n"
)


class IndexerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.fontes = self.root / "fontes"
        (self.fontes / "sub").mkdir(parents=True)
        (self.fontes / "a.md").write_text("# Alfa\nTrata de sincronização idempotente do vault.", encoding="utf-8")
        (self.fontes / "sub" / "b.md").write_text("# Beta\nTrata de backup e restauração do banco.", encoding="utf-8")
        (self.fontes / "ignorar.bin").write_bytes(b"\x00\x01\x02binario")
        data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"))

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_indexing_requires_an_explicit_authorized_root(self):
        with self.assertRaises(ValueError):
            KnowledgeIndexer(self.core, [])

    def test_path_outside_the_root_is_refused(self):
        indexador = KnowledgeIndexer(self.core, [self.fontes])
        with self.assertRaises(UnauthorizedSource):
            indexador._authorized(self.root / "fora.md")
        # E o truque clássico também não passa.
        with self.assertRaises(UnauthorizedSource):
            indexador._authorized(self.fontes / ".." / "fora.md")

    def test_indexing_is_incremental(self):
        indexador = KnowledgeIndexer(self.core, [self.fontes])
        primeiro = indexador.index()
        self.assertEqual(primeiro["indexed"], 2)
        self.assertEqual(primeiro["unchanged"], 0)
        self.assertEqual(primeiro["errors"], [])

        segundo = indexador.index()
        self.assertEqual(segundo["indexed"], 0)
        self.assertEqual(segundo["updated"], 0)
        self.assertEqual(segundo["unchanged"], 2, "arquivo inalterado não pode ser reindexado")

        (self.fontes / "a.md").write_text("# Alfa\nConteúdo trocado.", encoding="utf-8")
        terceiro = indexador.index()
        self.assertEqual(terceiro["updated"], 1)
        self.assertEqual(terceiro["unchanged"], 1)

    def test_indexed_files_carry_provenance(self):
        KnowledgeIndexer(self.core, [self.fontes]).index()
        arquivos = self.core.storage.list("file")
        self.assertEqual(len(arquivos), 2)
        for entidade in arquivos:
            self.assertTrue(entidade.metadata.get("source_file"))
            self.assertTrue(entidade.metadata.get("source_hash"))
            self.assertEqual(entidade.metadata.get("layer"), "knowledge")

    def test_non_text_files_are_skipped_not_failed(self):
        relatorio = KnowledgeIndexer(self.core, [self.fontes]).index(suffixes=(".md", ".bin"))
        self.assertEqual(relatorio["errors"], [])
        self.assertTrue(any("UTF-8" in s["reason"] for s in relatorio["skipped"]))


class RagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"), vault=self.root / "vault")
        self.core.sync()

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_grounded_answer_cites_every_passage(self):
        resposta = rag_answer(self.core, "sincronização idempotente", k=3)
        self.assertTrue(resposta["grounded"])
        self.assertTrue(resposta["passages"])
        self.assertEqual(len(resposta["citations"]), len(resposta["passages"]))
        for citacao in resposta["citations"]:
            self.assertTrue(citacao["id"])
            self.assertTrue(citacao["source"], "toda citação precisa de fonte")
        self.assertIn("[1]", resposta["context"])

    def test_without_evidence_it_admits_instead_of_guessing(self):
        resposta = rag_answer(self.core, "receita de bolo de fubá com goiabada", k=3)
        self.assertFalse(resposta["grounded"])
        self.assertEqual(resposta["passages"], [])
        self.assertEqual(resposta["context"], "")
        self.assertIn("Sem base para responder", resposta["note"])

    def test_latency_is_reported(self):
        self.assertIsInstance(rag_answer(self.core, "idempotente")["latency_ms"], float)


class BenchmarkTests(unittest.TestCase):
    def test_metrics_are_computed_correctly(self):
        consultas = [Query("q1", ["A"]), Query("q2", ["B", "C"])]
        # q1: acerto na posição 2. q2: acerto na posição 1, um dos dois relevantes.
        devolucoes = {"q1": ["X", "A", "Y"], "q2": ["B", "X", "Y"]}
        relatorio = run(lambda q: devolucoes[q.query], consultas, k=3, label="t")
        self.assertEqual(relatorio["queries_measured"], 2)
        self.assertAlmostEqual(relatorio["precision@3"], (1 / 3 + 1 / 3) / 2, places=4)
        self.assertAlmostEqual(relatorio["recall@3"], (1.0 + 0.5) / 2, places=4)
        self.assertAlmostEqual(relatorio["mrr"], (0.5 + 1.0) / 2, places=4)

    def test_queries_without_ground_truth_are_ignored_not_counted(self):
        relatorio = run(lambda q: ["A"], [Query("sem gabarito", [])], k=3, label="t")
        self.assertEqual(relatorio["queries_measured"], 0)
        self.assertEqual(relatorio["queries_ignored"], ["sem gabarito"])

    def test_small_sample_is_declared(self):
        self.assertIn("Amostra pequena", run(lambda q: ["A"], [Query("q", ["A"])], k=3, label="t")["note"])

    def test_compare_demands_a_real_gain(self):
        base = run(lambda q: ["A"], [Query("q", ["A"])], k=1, label="base")
        igual = run(lambda q: ["A"], [Query("q", ["A"])], k=1, label="igual")
        self.assertIn("não justifica", compare([base, igual], k=1)["verdict"])

        pior = run(lambda q: ["Z"], [Query("q", ["A"])], k=1, label="pior")
        self.assertIn("não justifica", compare([base, pior], k=1)["verdict"])

    def test_queryset_round_trip(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            caminho = Path(tmp) / "qs.json"
            caminho.write_text(json.dumps({"queries": [{"query": "q", "relevant": ["A"], "project": "p"}]}),
                               encoding="utf-8")
            consultas = load_queryset(caminho)
            self.assertEqual(consultas[0].query, "q")
            self.assertEqual(consultas[0].relevant, ["A"])
            self.assertEqual(consultas[0].project, "p")


if __name__ == "__main__":
    unittest.main()
