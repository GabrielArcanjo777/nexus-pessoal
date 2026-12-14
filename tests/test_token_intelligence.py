"""Token Intelligence (Excellence Engine §11, plano mestre §3.12).

O coração desta camada é uma regra: economia nunca sai do contexto
obrigatório. Os testes conferem contra a ENTRADA (marcadores únicos), não
contra outra saída do próprio módulo, e contam asserções para não passarem
vazios.
"""
import tempfile
import unittest
from pathlib import Path

from agent.compiler import MANDATORY_SECTIONS, ContextoObrigatorioNaoCabe
from agent.storage import Storage
from agent.token_intelligence import (
    EconomiaRecusada,
    ResultCache,
    SkillCatalog,
    TokenIntelligence,
    UsageLedger,
    deduplicate,
    evaluate_saving,
    fingerprint,
)


def marca(secao: str, n: int) -> str:
    return f"ZZTI-{secao}-{n:02d}"


def pacote(n: int = 6, duplicar: bool = True) -> dict:
    """Pacote no formato do TaskContextCompiler, com duplicatas propositais."""
    secoes = {}
    for nome in (*MANDATORY_SECTIONS, "contexto", "pendencias"):
        itens = [f"{marca(nome, i)} item com texto de tamanho razoável para custar tokens" for i in range(n)]
        if duplicar:
            itens += [itens[0], "  " + itens[1].upper() + "  "]  # exata e variação de caixa/espaço
        secoes[nome] = itens
    return {"project": {"slug": "alfa"}, "role": "executor", "goal": "meta", "notice": "x",
            "sections": secoes, "sources": [], "omitted": []}


def marcas_obrigatorias(pkg: dict) -> set[str]:
    achadas = set()
    for nome in MANDATORY_SECTIONS:
        for texto in pkg["sections"].get(nome, []):
            for token in texto.split():
                if token.upper().startswith("ZZTI-"):
                    achadas.add(token.upper())
    return achadas


class ContextoObrigatorioIntocavel(unittest.TestCase):
    def test_otimizacao_nunca_remove_obrigatorio_em_nenhum_teto(self):
        ti = TokenIntelligence()
        original = pacote()
        esperadas = {marca(n, i).upper() for n in MANDATORY_SECTIONS for i in range(6)}
        asserts = 0
        for teto in range(50, 4000, 97):
            with self.subTest(teto=teto):
                try:
                    resultado = ti.optimize(original, max_tokens=teto)
                except ContextoObrigatorioNaoCabe as erro:
                    # Bloqueio é o desfecho correto quando não cabe; nada é devolvido.
                    self.assertGreater(erro.necessario, teto)
                    asserts += 1
                    continue
                self.assertEqual(marcas_obrigatorias(resultado.package), esperadas)
                for nome in MANDATORY_SECTIONS:
                    for texto in resultado.package["sections"][nome]:
                        self.assertNotIn("truncado", texto)
                asserts += 1
                if not resultado.send_allowed:
                    self.assertTrue(resultado.blocked_reason)
        self.assertGreater(asserts, 10)

    def test_obrigatorio_que_nao_cabe_bloqueia_em_vez_de_cortar(self):
        ti = TokenIntelligence()
        with self.assertRaises(ContextoObrigatorioNaoCabe):
            ti.optimize(pacote(n=40), max_tokens=300)

    def test_complementar_acima_do_teto_bloqueia_envio_sem_cortar(self):
        ti = TokenIntelligence()
        pkg = pacote(n=4, duplicar=False)
        pkg["sections"]["contexto"] = ["complementar " * 400]
        obrig = ti.estimate(pkg).mandatory_tokens
        resultado = ti.optimize(pkg, max_tokens=obrig + 120)
        self.assertFalse(resultado.send_allowed)
        self.assertIn("TaskContextCompiler", resultado.blocked_reason)
        self.assertEqual(resultado.package["sections"]["contexto"], pkg["sections"]["contexto"])

    def test_pacote_de_entrada_nao_e_mutado(self):
        ti = TokenIntelligence()
        pkg = pacote()
        copia = {k: (dict(v) if isinstance(v, dict) else v) for k, v in pkg.items()}
        antes = {n: list(v) for n, v in pkg["sections"].items()}
        ti.optimize(pkg, max_tokens=10_000)
        self.assertEqual({n: list(v) for n, v in pkg["sections"].items()}, antes)
        self.assertEqual(pkg["project"], copia["project"])

    def test_economia_que_toca_obrigatorio_ou_reduz_qualidade_e_recusada(self):
        recusa = evaluate_saving("resumir", 1000, 400, quality_before=0.9, quality_after=0.9,
                                 touched_sections=["restricoes"])
        self.assertFalse(recusa.applied)
        self.assertIn("restricoes", recusa.reason)
        pior = evaluate_saving("modelo-menor", 1000, 400, quality_before=0.9, quality_after=0.8)
        self.assertFalse(pior.applied)
        sem_medida = evaluate_saving("cortar-fontes", 1000, 400, quality_before=None, quality_after=None)
        self.assertFalse(sem_medida.applied)
        ok = evaluate_saving("dedup", 1000, 900, quality_before=0.9, quality_after=0.9)
        self.assertTrue(ok.applied)
        with self.assertRaises(EconomiaRecusada):
            pior.raise_if_refused()


class Deduplicacao(unittest.TestCase):
    def test_duplicata_removida_preserva_ultima_ocorrencia_com_proveniencia(self):
        entradas = [
            {"text": "Usar SQLite local", "source": {"id": "DEC-1", "file": "aop.md"}},
            {"text": "outra coisa", "source": {"id": "X"}},
            {"text": "usar  sqlite LOCAL", "source": {"id": "DEC-1", "file": "aop.md"}},
            {"text": "Usar SQLite local", "source": {"id": "MEM-9", "file": "vault/n.md"}},
        ]
        resultado = deduplicate(entradas)
        textos = [e["text"] for e in resultado.kept]
        self.assertEqual(len(textos), 2)
        sobrevivente = resultado.kept[-1]
        # A última ocorrência (proveniência diferente) é a que fica, com sua fonte.
        self.assertEqual(sobrevivente["source"]["id"], "MEM-9")
        # E nenhuma proveniência se perde: as demais ficam anexadas.
        ids = {s.get("id") for s in sobrevivente["provenance"]}
        self.assertEqual(ids, {"DEC-1", "MEM-9"})
        self.assertEqual(len(resultado.removed), 2)
        self.assertTrue(all(r["kept_as"] == 3 for r in resultado.removed))

    def test_dedup_no_pacote_economiza_e_registra(self):
        ti = TokenIntelligence()
        pkg = pacote()
        resultado = ti.optimize(pkg, max_tokens=50_000)
        self.assertTrue(resultado.send_allowed)
        self.assertLess(resultado.tokens_after, resultado.tokens_before)
        self.assertTrue(resultado.duplicates_removed)
        for nome in pkg["sections"]:
            self.assertEqual(len(resultado.package["sections"][nome]), 6)

    def test_textos_parecidos_mas_diferentes_nao_sao_fundidos(self):
        r = deduplicate([{"text": "Não apagar o vault"}, {"text": "Apagar o vault"}])
        self.assertEqual(len(r.kept), 2)


class CacheIsolado(unittest.TestCase):
    def setUp(self):
        self.cache = ResultCache()
        self.fontes = {"a.py": "print(1)"}

    def put(self, projeto="alfa", modelo="m1", contexto="ctx", fontes=None, verificado=True):
        return self.cache.put(projeto, "query", "RESULTADO", model=modelo, context=contexto,
                              sources=fontes or self.fontes, verified=verificado,
                              evidence="teste 3/3" if verificado else None)

    def test_cache_nao_cruza_projetos(self):
        self.put("alfa")
        outro = self.cache.get("beta", "query", model="m1", context="ctx", sources=self.fontes)
        self.assertFalse(outro.hit)
        self.assertIsNone(outro.result)
        mesmo = self.cache.get("alfa", "query", model="m1", context="ctx", sources=self.fontes)
        self.assertTrue(mesmo.hit)

    def test_fonte_alterada_invalida(self):
        self.put()
        r = self.cache.get("alfa", "query", model="m1", context="ctx", sources={"a.py": "print(2)"})
        self.assertFalse(r.hit)
        self.assertEqual(r.reason, "source_changed")
        # Invalidado de verdade: voltar à fonte antiga não ressuscita a entrada.
        r2 = self.cache.get("alfa", "query", model="m1", context="ctx", sources=self.fontes)
        self.assertFalse(r2.hit)

    def test_fonte_removida_ou_nova_invalida(self):
        self.put(fontes={"a.py": "1", "b.py": "2"})
        self.assertEqual(self.cache.get("alfa", "query", model="m1", context="ctx", sources={"a.py": "1"}).reason, "source_changed")

    def test_fonte_em_disco_alterada_invalida(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "f.txt"
            arq.write_text("v1", encoding="utf-8")
            self.cache.put("alfa", "q", "R", model="m1", context="c", sources=[arq], verified=True, evidence="e")
            self.assertTrue(self.cache.get("alfa", "q", model="m1", context="c", sources=[arq]).hit)
            arq.write_text("v2", encoding="utf-8")
            self.assertEqual(self.cache.get("alfa", "q", model="m1", context="c", sources=[arq]).reason, "source_changed")

    def test_modelo_ou_contexto_mudou_invalida(self):
        self.put()
        self.assertEqual(self.cache.get("alfa", "query", model="m2", context="ctx", sources=self.fontes).reason, "model_changed")
        self.put()
        self.assertEqual(self.cache.get("alfa", "query", model="m1", context="ctx2", sources=self.fontes).reason, "context_changed")

    def test_resultado_nao_verificado_nao_e_reaproveitado(self):
        self.put(verificado=False)
        r = self.cache.get("alfa", "query", model="m1", context="ctx", sources=self.fontes)
        self.assertFalse(r.hit)
        self.assertEqual(r.reason, "not_verified")

    def test_verificado_sem_evidencia_e_recusado(self):
        with self.assertRaises(ValueError):
            self.cache.put("alfa", "q", "R", model="m", context="c", sources={}, verified=True, evidence=None)

    def test_reaproveitado_vem_marcado(self):
        self.put()
        r = self.cache.get("alfa", "query", model="m1", context="ctx", sources=self.fontes)
        self.assertTrue(r.reused)
        entregue = r.as_delivery()
        self.assertTrue(entregue["reused"])
        self.assertIn("reaproveitado", entregue["reuse_notice"].lower())
        self.assertEqual(entregue["evidence"], "teste 3/3")
        self.assertEqual(entregue["project"], "alfa")
        self.assertEqual(self.cache.reuse_log[-1]["project"], "alfa")

    def test_falta_nao_pode_ser_entregue(self):
        r = self.cache.get("alfa", "nada", model="m1", context="ctx", sources={})
        with self.assertRaises(LookupError):
            r.as_delivery()

    def test_projeto_vazio_recusado(self):
        with self.assertRaises(ValueError):
            self.cache.put("", "q", "R", model="m", context="c", sources={}, verified=True, evidence="e")

    def test_fingerprint_estavel_e_sensivel(self):
        self.assertEqual(fingerprint({"b": 1, "a": 2}), fingerprint({"a": 2, "b": 1}))
        self.assertNotEqual(fingerprint("x"), fingerprint("y"))


class EstimadoVersusReal(unittest.TestCase):
    def test_diferenca_registrada_por_tarefa_modelo_agente(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp) / "t.db", Path(tmp) / "events.jsonl")
            try:
                ledger = UsageLedger(storage)
                run = ledger.record_estimate(project="alfa", task_id="TASK-1", model="m1", agent="executor",
                                             estimated_input=1000, estimated_output=200)
                registro = ledger.record_actual(run, actual_input=1250, actual_output=150)
                self.assertEqual(registro["delta_input"], 250)
                self.assertEqual(registro["delta_output"], -50)
                self.assertAlmostEqual(registro["error_pct_total"], 200 / 1200 * 100, places=3)
                ledger.record_actual(ledger.record_estimate(project="alfa", task_id="TASK-2", model="m2", agent="reviewer",
                                                            estimated_input=100), actual_input=100)
                por_modelo = ledger.summary("model")
                self.assertEqual(por_modelo["m1"]["actual_total"], 1400)
                self.assertEqual(por_modelo["m2"]["delta_total"], 0)
                self.assertIn("TASK-1", ledger.summary("task"))
                self.assertIn("reviewer", ledger.summary("agent"))
                nomes = [m["name"] for m in storage.metrics()]
                self.assertIn("token_usage_estimated", nomes)
                self.assertIn("token_usage_actual", nomes)
                self.assertIn("token_estimate_delta", nomes)
                delta = [m for m in storage.metrics() if m["name"] == "token_estimate_delta"][0]
                self.assertEqual(delta["value"], 200)
                self.assertEqual(delta["metadata"]["model"], "m1")
                self.assertEqual(delta["metadata"]["agent"], "executor")
                self.assertEqual(delta["metadata"]["task_id"], "TASK-1")
            finally:
                storage.close()

    def test_real_sem_estimativa_ou_duplicado_e_recusado(self):
        ledger = UsageLedger()
        with self.assertRaises(KeyError):
            ledger.record_actual("RUN-404", actual_input=1)
        run = ledger.record_estimate(project="p", task_id="t", model="m", agent="a", estimated_input=1)
        ledger.record_actual(run, actual_input=1)
        with self.assertRaises(ValueError):
            ledger.record_actual(run, actual_input=2)

    def test_estimativa_antes_da_execucao(self):
        ti = TokenIntelligence()
        est = ti.estimate(pacote(duplicar=False), reserved_output=500, context_window=2000)
        self.assertGreater(est.total_tokens, est.mandatory_tokens)
        self.assertEqual(set(est.by_section), set(pacote()["sections"]))
        self.assertEqual(est.fits_window, est.total_tokens + 500 <= 2000)


class SkillSobDemanda(unittest.TestCase):
    def test_skill_so_carrega_quando_pedida_e_uma_vez(self):
        chamadas = []

        def loader():
            chamadas.append(1)
            return "# Skill de SQL\nconteúdo longo " * 50

        catalogo = SkillCatalog()
        catalogo.register("sql", "consultas SQL", loader, triggers=("sql", "consulta"))
        catalogo.register("pdf", "PDFs", lambda: chamadas.append("pdf") or "pdf", triggers=("pdf",))
        indice = catalogo.index()
        self.assertEqual(chamadas, [])
        self.assertEqual({i["name"] for i in indice}, {"sql", "pdf"})
        self.assertEqual(catalogo.select("otimizar uma consulta SQL lenta"), ["sql"])
        corpo = catalogo.load("sql")
        catalogo.load("sql")
        self.assertEqual(chamadas, [1])
        self.assertIn("Skill de SQL", corpo)
        self.assertEqual(catalogo.loaded(), ["sql"])
        self.assertGreater(catalogo.tokens_loaded(), 0)
        catalogo.invalidate("sql")
        catalogo.load("sql")
        self.assertEqual(chamadas, [1, 1])

    def test_skill_desconhecida(self):
        with self.assertRaises(KeyError):
            SkillCatalog().load("nada")


if __name__ == "__main__":
    unittest.main()
