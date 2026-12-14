"""Excellence Engine ligado ao fluxo real (pedido §16, item 14: integração).

A revisão de integração mostrou que testes isolados com dublês passam e mesmo
assim a ligação real falha. Por isso estes testes montam a cadeia com os módulos
REAIS: vault fictício sincronizado pelo ContextPort, catálogo fictício lido do
disco pelo model_registry, ponte do catálogo, router, registro e composer de
skills, critérios do outcome_benchmark e AdaptiveLearning. Tudo em diretório
temporário; banco, event log e vault reais ficam intocados.
"""
from __future__ import annotations

import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent.adaptive_learning import AdaptiveLearning, InMemoryHistory
from agent.compiler import MANDATORY_SECTIONS, ContextoObrigatorioNaoCabe
from agent.context_core import ContextPort
from agent.domain_intelligence import DomainIdentification
from agent.excellence_contracts import ExcellencePlan, ValidationKind
from agent.intent_intelligence import IntentAnalysis
from agent.model_router import OK, SEM_OPCOES, Recommendation
from agent.skill_composer import Composition
from agent.skill_registry import Quality, SecurityStatus, Skill, SkillRegistry
from agent.storage import Storage
from agent.token_intelligence import OptimizationResult
from agent import outcome_benchmark as ob

AGORA = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)

OBJETIVO = "Corrigir a sincronizacao do modulo de exportacao em python"

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nRuntime local de memória em SQLite.\n\n"
    "## Responsabilidades\n"
    "Atuar como executor do projeto.\n"
    "### Limites\n- Limite ZZLIM-01: não pode publicar.\n- Limite ZZLIM-02: não pode apagar fonte.\n\n"
    "## Requisitos\n"
    "- Requisito ZZREQ-01: exportação preserva a ordem.\n"
    "### Critérios de aceite\n- [ ] ZZCRI-01: a sincronização é idempotente.\n\n"
    "## Supervisão humana (HITL)\n- ZZHITL-01: aprovação humana para publicar.\n"
)


def _modelo(model_id: str, **extra) -> dict:
    base = {"provider": "prov-teste", "model_id": model_id, "context_window": 200000,
            "capabilities": ["coding", "reasoning"], "tools": True,
            "pricing": {"input_per_mtok": 3.0, "output_per_mtok": 15.0, "currency": "USD"},
            "availability": "disponivel", "source": "https://exemplo.invalid/doc",
            "verified_at": AGORA.date().isoformat()}
    base.update(extra)
    return base


class Ambiente:
    """Vault, workspace, catálogo e skills fictícios num diretório temporário."""

    def __init__(self, modelos: list[dict] | None):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        projeto = self.root / "vault" / "02 - Projetos" / "Exemplo"
        projeto.mkdir(parents=True)
        (projeto / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        self.vault = self.root / "vault"
        self.workspace = self.root / "ws"
        self.catalogo = self.root / "catalogo.json"
        self.catalogo.write_text(json.dumps({"schema_version": 1, "models": modelos or []}), encoding="utf-8")
        self.skills_dir = self.root / "skills"
        self.skills_dir.mkdir()
        (self.skills_dir / "revisao-python.md").write_text(
            "Use pytest para provar a correção.\nRode a suíte inteira antes de concluir.", encoding="utf-8")

    def core(self) -> ContextPort:
        data = self.workspace / ".ai-agent"
        core = ContextPort(Storage(data / "agent.db", data / "events.jsonl"), vault=self.vault)
        core.sync()
        return core

    def skills(self) -> SkillRegistry:
        return SkillRegistry([Skill(
            id="revisao-python", name="Revisão Python", description="Revisa correções em Python",
            version="1.0.0", domains=("desenvolvimento_software",), tasks=("correcao",),
            required_tools=("pytest",), provenance="local:teste", license="MIT",
            quality=Quality.TESTED, security=SecurityStatus.VERIFIED)])

    def close(self) -> None:
        self.tmp.cleanup()


def _sem_rede(*_a, **_k):
    raise AssertionError("o motor tentou abrir conexão de rede")


class EngineCase(unittest.TestCase):
    modelos: list[dict] | None = None

    def setUp(self):
        from agent.excellence_engine import ExcellenceEngine, FileInstructionSource
        self.amb = Ambiente(self.modelos)
        self.core = self.amb.core()
        self.engine = ExcellenceEngine(
            self.core, catalog_path=self.amb.catalogo, skill_registry=self.amb.skills(),
            instructions=FileInstructionSource(self.amb.skills_dir), now=AGORA)

    def tearDown(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.amb.close()


class CadeiaRealTests(EngineCase):
    modelos = [_modelo("modelo-teste")]

    def test_ponta_a_ponta_com_os_modulos_reais(self):
        with mock.patch.object(socket.socket, "connect", _sem_rede):
            resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)

        # Cada elo é o tipo real do módulo, não um dublê.
        self.assertIsInstance(resultado.intent, IntentAnalysis)
        self.assertIsInstance(resultado.domains, DomainIdentification)
        self.assertIsInstance(resultado.optimization, OptimizationResult)
        self.assertIsInstance(resultado.recommendation, Recommendation)
        self.assertIsInstance(resultado.composition, Composition)
        self.assertIsInstance(resultado.plan, ExcellencePlan)

        self.assertEqual(resultado.intent.objective.action, "corrigir")
        self.assertEqual(resultado.domains.label, "desenvolvimento_software")

        # Contexto do AOP chegou inteiro: o obrigatório está no pacote e nada dele foi omitido.
        secoes = resultado.optimization.package["sections"]
        restricoes = " ".join(secoes["restricoes"])
        for marca in ("ZZLIM-01", "ZZLIM-02", "ZZHITL-01"):
            self.assertIn(marca, restricoes)
        self.assertIn("ZZCRI-01", " ".join(secoes["criterios_aceite"]))
        omitidas = {o.get("section") for o in resultado.optimization.package.get("omitted", [])}
        self.assertFalse(omitidas & set(MANDATORY_SECTIONS))

        # Catálogo do disco → ponte → router.
        self.assertEqual(resultado.recommendation.status, OK)
        self.assertEqual(resultado.recommendation.recommended, "modelo-teste")
        self.assertEqual(resultado.plan.suggested_model, "modelo-teste")

        # Registro e composer reais: a instrução foi lida do arquivo, sob demanda.
        self.assertIn("revisao-python", resultado.composition.ids)
        self.assertIn("revisao-python", resultado.composition.loaded_ids)
        self.assertIn("pytest", resultado.composition.tools)

        saida = resultado.to_dict()
        for chave in ("objetivo", "estrategia", "modelo", "skills", "ferramentas",
                      "consumo", "criterios_qualidade", "desconhecido", "planner", "envio"):
            self.assertIn(chave, saida)
        self.assertEqual(saida["modelo"]["escolhido"], "modelo-teste")
        self.assertIn("pytest", saida["ferramentas"]["exigidas_pelas_skills"])

        # Critérios: do outcome_benchmark (entrega de software) e do contrato AOP.
        ids = {c.get("id") for c in saida["criterios_qualidade"]}
        self.assertIn("sw_sintaxe", ids)
        textos = " ".join(c["descricao"] for c in saida["criterios_qualidade"])
        self.assertIn("ZZCRI-01", textos)

        # Consumo: o que o Token Intelligence mediu, mais as instruções das skills.
        consumo = saida["consumo"]
        self.assertEqual(consumo["contexto_tokens"], resultado.optimization.tokens_after)
        self.assertEqual(consumo["skills_tokens"], resultado.composition.total_tokens)
        self.assertEqual(consumo["entrada_total_estimada"],
                         resultado.optimization.tokens_after + resultado.composition.total_tokens)
        self.assertEqual(consumo["saida_tokens"], "desconhecido")

        # Planner ainda não entregue: o resultado diz isso.
        self.assertEqual(saida["planner"]["status"], "minimo_provisorio")
        itens = " ".join(d["item"] for d in saida["desconhecido"])
        self.assertIn("planner", itens)

        # Nada foi enviado a provedor.
        self.assertFalse(saida["envio"]["enviado"])
        json.dumps(saida, ensure_ascii=False)  # serializável para a CLI

    def test_tarefa_critica_exige_validacao_humana_no_plano(self):
        resultado = self.engine.plan(
            "exemplo", "Corrigir uma falha critica de seguranca no login de producao", max_tokens=3000)
        self.assertEqual(resultado.intent.complexity, "critica")
        self.assertTrue(any(p.kind is ValidationKind.HUMAN for p in resultado.plan.validation_steps))

    def test_planner_injetado_substitui_o_minimo(self):
        from agent.excellence_engine import PlannerOutput

        class Planner:
            def plan(self, entrada):
                self.recebido = entrada
                return PlannerOutput(strategy="estratégia do planner", steps=("passo único",),
                                     required_agents=("executor",), validation_steps=(), source="planner")

        planner = Planner()
        from agent.excellence_engine import ExcellenceEngine, FileInstructionSource
        engine = ExcellenceEngine(self.core, catalog_path=self.amb.catalogo, skill_registry=self.amb.skills(),
                                  instructions=FileInstructionSource(self.amb.skills_dir), now=AGORA,
                                  planner=planner)
        resultado = engine.plan("exemplo", OBJETIVO, max_tokens=3000)
        self.assertEqual(resultado.to_dict()["planner"]["status"], "planner")
        self.assertEqual(resultado.plan.strategy, "estratégia do planner")
        self.assertIs(planner.recebido.recommendation, resultado.recommendation)


class CatalogoVazioTests(EngineCase):
    modelos = []

    def test_catalogo_vazio_da_sem_opcoes_com_motivo(self):
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)
        self.assertEqual(resultado.recommendation.status, SEM_OPCOES)
        self.assertIsNone(resultado.recommendation.recommended)
        modelo = resultado.to_dict()["modelo"]
        self.assertIsNone(modelo["escolhido"])
        self.assertEqual(modelo["status"], SEM_OPCOES)
        self.assertIn("catálogo", modelo["motivo"])
        self.assertEqual(modelo["opcoes"], [])
        # Nenhum id de modelo inventado no plano.
        self.assertNotIn("modelo", resultado.plan.suggested_model.split("/")[-1].replace("nenhum", ""))
        itens = " ".join(d["item"] for d in resultado.to_dict()["desconhecido"])
        self.assertIn("modelo", itens)
        self.assertFalse(resultado.to_dict()["pronto"])


class CatalogoSoComDadoAntigoTests(EngineCase):
    modelos = [_modelo("modelo-velho", verified_at=(AGORA - timedelta(days=400)).date().isoformat())]

    def test_modelo_nao_recomendavel_vira_sem_opcoes_e_motivo_do_catalogo(self):
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)
        self.assertEqual(resultado.recommendation.status, SEM_OPCOES)
        modelo = resultado.to_dict()["modelo"]
        self.assertIsNone(modelo["escolhido"])
        self.assertIn("modelo-velho", " ".join(modelo["excluidos_pelo_catalogo"]))
        self.assertIn("antigo", " ".join(modelo["excluidos_pelo_catalogo"].values()))


class OrcamentoPequenoTests(EngineCase):
    modelos = [_modelo("modelo-teste")]

    def test_obrigatorio_que_nao_cabe_sobe_como_excecao(self):
        with self.assertRaises(ContextoObrigatorioNaoCabe) as ctx:
            self.engine.plan("exemplo", OBJETIVO, max_tokens=200)
        self.assertGreater(ctx.exception.faltam, 0)


class AprendizadoTests(EngineCase):
    modelos = [_modelo("modelo-teste")]

    def _entrega_software(self):
        return {"fontes": {"m.py": "def f():\n    return 1\n"},
                "saida_esperada": "ok", "saida_observada": "ok"}

    def test_resultado_avaliado_e_registrado_no_aprendizado(self):
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)
        avaliacao = ob.avaliar_entrega("software", self._entrega_software())
        registro = self.engine.record_outcome(
            resultado, execution_id="exec-1", model_id="modelo-teste", outcome=avaliacao,
            tokens_actual=1234, duration_seconds=3.5, timestamp=AGORA.isoformat())
        self.assertTrue(registro.accepted, registro.reason)

        guardados = self.engine.learning.history.records()
        self.assertEqual(len(guardados), 1)
        r = guardados[0]
        self.assertEqual(r.model_id, "modelo-teste")
        self.assertEqual(r.project_id, "exemplo")
        self.assertEqual(r.task_category, resultado.intent.task["task_type"])
        self.assertEqual(r.task_domain, "desenvolvimento_software")
        self.assertEqual(r.tokens_actual, 1234)
        self.assertEqual(r.tokens_estimated, resultado.to_dict()["consumo"]["entrada_total_estimada"])
        self.assertIn("revisao-python", r.skills_used)
        self.assertIsNotNone(r.evaluation)
        # A avaliação veio do outcome_benchmark: incompleta (revisão humana pendente) não vira aprovação.
        self.assertIsNone(r.evaluation.passed)
        self.assertEqual(r.evaluation.evaluator, "outcome_benchmark")

    def test_avaliacao_externa_no_formato_outcome_like(self):
        from agent.adaptive_learning import Evaluation
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)

        class Avaliacao:
            method = "revisao_humana"
            score = 0.9
            passed = True
            evaluator = "humano:revisor"

        self.engine.record_outcome(resultado, execution_id="exec-2", model_id="modelo-teste",
                                   outcome=Avaliacao(), timestamp=AGORA.isoformat())
        r = self.engine.learning.history.records()[0]
        self.assertIsInstance(r.evaluation, Evaluation)
        self.assertEqual(r.evaluation.method, "human_review")
        self.assertTrue(r.evaluation.passed)

    def test_execucao_repetida_nao_e_registrada_duas_vezes(self):
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)
        avaliacao = ob.avaliar_entrega("software", self._entrega_software())
        self.engine.record_outcome(resultado, execution_id="exec-3", model_id="modelo-teste",
                                   outcome=avaliacao, timestamp=AGORA.isoformat())
        segundo = self.engine.record_outcome(resultado, execution_id="exec-3", model_id="modelo-teste",
                                             outcome=avaliacao, timestamp=AGORA.isoformat())
        self.assertFalse(segundo.accepted)
        self.assertEqual(len(self.engine.learning.history.records()), 1)

    def test_historico_do_aprendizado_alimenta_o_router(self):
        from agent.excellence_engine import LearningHistory
        resultado = self.engine.plan("exemplo", OBJETIVO, max_tokens=3000)

        class Avaliacao:
            method = "teste_automatizado"
            score = 1.0
            passed = True
            evaluator = "unittest"

        self.engine.record_outcome(resultado, execution_id="exec-4", model_id="modelo-teste",
                                   outcome=Avaliacao(), timestamp=AGORA.isoformat())
        stats = LearningHistory(self.engine.learning).stats_for(
            "modelo-teste", resultado.intent.task["task_type"])
        self.assertIsNotNone(stats)
        self.assertEqual(stats.samples, 1)
        self.assertIsNone(LearningHistory(self.engine.learning).stats_for("outro", "correcao"))

    def test_aprendizado_padrao_e_em_memoria(self):
        self.assertIsInstance(self.engine.learning, AdaptiveLearning)
        self.assertIsInstance(self.engine.learning.history, InMemoryHistory)


class ComandoPlanTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente([_modelo("modelo-teste")])

    def tearDown(self):
        self.amb.close()

    def _rodar(self, *args) -> tuple[int, str]:
        from agent.cli import main
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            codigo = main(list(args))
        return codigo, buffer.getvalue()

    def test_plan_imprime_o_resultado_sem_enviar_nada(self):
        codigo, _ = self._rodar("aop-sync", "--workspace", str(self.amb.workspace), "--vault", str(self.amb.vault))
        self.assertEqual(codigo, 0)
        with mock.patch.object(socket.socket, "connect", _sem_rede):
            codigo, texto = self._rodar("plan", "--workspace", str(self.amb.workspace),
                                        "--vault", str(self.amb.vault), "--project", "exemplo",
                                        "--goal", OBJETIVO, "--catalog", str(self.amb.catalogo),
                                        "--max-tokens", "3000")
        self.assertEqual(codigo, 0, texto)
        saida = json.loads(texto)
        self.assertEqual(saida["objetivo"]["acao"], "corrigir")
        self.assertIn(saida["modelo"]["status"], (OK, SEM_OPCOES))
        self.assertFalse(saida["envio"]["enviado"])
        self.assertIn("desconhecido", saida)

    def test_plan_com_orcamento_pequeno_sai_com_codigo_3(self):
        self._rodar("aop-sync", "--workspace", str(self.amb.workspace), "--vault", str(self.amb.vault))
        codigo, texto = self._rodar("plan", "--workspace", str(self.amb.workspace), "--project", "exemplo",
                                    "--goal", OBJETIVO, "--catalog", str(self.amb.catalogo),
                                    "--max-tokens", "200")
        self.assertEqual(codigo, 3)
        self.assertEqual(json.loads(texto)["erro"], "ContextoObrigatorioNaoCabe")

    def test_plan_exige_project(self):
        with self.assertRaises(SystemExit):
            with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                self._rodar("plan", "--workspace", str(self.amb.workspace), "--goal", OBJETIVO)


if __name__ == "__main__":
    unittest.main()
