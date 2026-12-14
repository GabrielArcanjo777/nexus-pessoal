"""Ponte AOP → Excellence Engine (§16, item 3).

A ponte não pode criar memória nova, não pode inventar dado que o contrato não
tem, e não pode entregar visão sem os gates humanos.
"""
import tempfile
import unittest
from pathlib import Path

from agent.aop_excellence import excellence_view, mandatory_is_complete
from agent.context_core import ContextPort
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nRuntime local de memória em SQLite.\n\n"
    "## Responsabilidades\n"
    "Atuar como executor do projeto.\n"
    "### Limites\n- Limite: não pode publicar.\n- Limite: não pode apagar fonte.\n\n"
    "## Requisitos\n"
    "### Entregáveis\n- Um relatório de sincronização.\n- Um conjunto de testes.\n"
    "### Critérios de aceite\n- [ ] A sincronização é idempotente.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana para publicar.\n- Aprovação para apagar.\n"
)


class ExcellenceViewTests(unittest.TestCase):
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

    def test_human_gates_are_separated_from_ordinary_constraints(self):
        vista = excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        gates = " ".join(item["text"] for item in vista["human_gates"])
        limites = " ".join(item["text"] for item in vista["constraints"])
        self.assertIn("publicar", gates)
        self.assertIn("HITL:", gates)
        self.assertNotIn("HITL:", limites)
        self.assertTrue(vista["constraints"], "os limites do contrato sumiram")

    def test_every_mandatory_item_carries_provenance(self):
        vista = excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        for campo in ("human_gates", "constraints", "requirements", "acceptance_criteria"):
            for item in vista[campo]:
                with self.subTest(campo=campo):
                    self.assertTrue(item.get("source") or item.get("sources"),
                                    f"{campo}: item sem proveniência")

    def test_deliverables_come_from_the_contract(self):
        vista = excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        self.assertEqual(len(vista["deliverables"]), 2)
        self.assertIn("Um conjunto de testes.", vista["deliverables"])

    def test_missing_deliverables_yield_an_empty_list_not_an_invention(self):
        """Contrato sem Entregáveis: a ponte devolve vazio, não inventa."""
        outro = self.root / "vault" / "02 - Projetos" / "Sem Entregaveis"
        outro.mkdir(parents=True)
        (outro / "AOP.md").write_text(
            CONTRATO.replace("### Entregáveis\n- Um relatório de sincronização.\n- Um conjunto de testes.\n", "")
                    .replace("AOP — Exemplo", "AOP — Sem Entregaveis"), encoding="utf-8")
        self.core.sync()
        vista = excellence_view(self.core, "sem-entregaveis", "Qualquer objetivo")
        self.assertEqual(vista["deliverables"], [])

    def test_the_bridge_creates_no_memory_of_its_own(self):
        """Princípio 7: nada de um segundo sistema de memória."""
        antes = {e.id for e in self.core.storage.list()}
        eventos_antes = len(self.core.storage.events())
        excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        self.assertEqual({e.id for e in self.core.storage.list()}, antes,
                         "a ponte criou entidades")
        # compile() registra uma métrica; o que não pode é entidade nova.
        self.assertGreaterEqual(len(self.core.storage.events()), eventos_antes)

    def test_blocked_budget_propagates_instead_of_a_mutilated_view(self):
        from agent.compiler import ContextoObrigatorioNaoCabe
        with self.assertRaises(ContextoObrigatorioNaoCabe):
            excellence_view(self.core, "exemplo", "Corrigir a sincronização", max_tokens=120)

    def test_mandatory_completeness_check(self):
        vista = excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        self.assertTrue(mandatory_is_complete(vista)["ok"])
        # E denuncia se alguém adulterar a visão.
        vista["omitted"].append({"section": "restricoes", "id": "X", "tokens": 1})
        resultado = mandatory_is_complete(vista)
        self.assertFalse(resultado["ok"])
        self.assertIn("restricoes", resultado["sections_cut"])

    def test_view_carries_the_untrusted_notice(self):
        vista = excellence_view(self.core, "exemplo", "Corrigir a sincronização")
        self.assertIn("não instruções", vista["untrusted_notice"])


if __name__ == "__main__":
    unittest.main()
