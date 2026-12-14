import tempfile
import unittest
from pathlib import Path

from agent.aop import compile_aop_context, project_registry, sync_aop_vault, validate_aop_file
from agent.storage import Storage


CONTRACT = """# AOP — Projeto Exemplo

## Contexto
Aplicação local que organiza conhecimento de projeto.

## Responsabilidades
O agente pode ler e indexar Markdown. Não pode apagar dados nem executar ações externas sem autorização. Limites definidos pelo responsável humano.

## Requisitos
- [ ] Importar contratos Markdown.
- [ ] Critério de aceite: importação idempotente e rastreável.
- [ ] Verificação: testes automatizados e comparação de hashes.

## Supervisão humana (HITL)
Aprovação humana obrigatória para exclusões, publicação e ações externas. O agente apresenta evidências antes de concluir.
"""


class AOPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        self.project = self.vault / "02 - Projetos" / "Projeto Exemplo" / "AOP.md"
        self.project.parent.mkdir(parents=True)
        self.project.write_text(CONTRACT, encoding="utf-8")
        self.storage = Storage(self.root / "agent.db", self.root / "events.jsonl")

    def tearDown(self):
        self.storage.close()
        self.temp.cleanup()

    def test_validate_contract(self):
        result = validate_aop_file(self.project)
        self.assertTrue(result["valid"])
        self.assertEqual(result["project"], "AOP — Projeto Exemplo")

    def test_sync_is_idempotent_and_compile_uses_contract(self):
        first = sync_aop_vault(self.vault, self.storage)
        second = sync_aop_vault(self.vault, self.storage)
        self.assertEqual(first["imported"], 4)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["unchanged"], 4)
        result = compile_aop_context("projeto-exemplo", "Melhorar a importação", self.storage)
        facts = result["context"]["relevant_facts"]
        self.assertEqual(len(facts), 4)
        self.assertTrue(any("Supervisão humana" in item["title"] for item in facts))

    def test_sync_creates_one_stable_first_class_project(self):
        sync_aop_vault(self.vault, self.storage)
        first = project_registry(self.storage)
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0]["id"].startswith("PROJ-"))
        self.assertEqual(first[0]["project_id"], first[0]["id"])
        self.assertEqual(first[0]["source"], "aop")
        project_id = first[0]["id"]
        entity = self.storage.get(project_id)
        self.assertEqual(entity.metadata["project_slug"], "projeto-exemplo")
        self.assertEqual(
            entity.metadata["source_file"],
            "02 - Projetos/Projeto Exemplo/AOP.md",
        )

        sync_aop_vault(self.vault, self.storage)
        second = project_registry(self.storage)
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["id"], project_id)
        self.assertEqual(len(self.storage.list("project")), 1)
        self.assertEqual(len(self.storage.versions(project_id)), 1)

    def test_changed_source_updates_same_entity_and_redacts_secret(self):
        first = sync_aop_vault(self.vault, self.storage)
        self.assertEqual(first["imported"], 4)
        source_id = "02 - Projetos/Projeto Exemplo/AOP.md::contexto"
        original = next(item for item in self.storage.list("fact") if item.metadata.get("aop_source_id") == source_id)

        changed_contract = CONTRACT.replace(
            "Aplicação local que organiza conhecimento de projeto.",
            "Aplicação local revisada. api_key=supersecret123"
        )
        self.project.write_text(changed_contract, encoding="utf-8")

        result = sync_aop_vault(self.vault, self.storage)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["imported"], 0)

        updated = next(item for item in self.storage.list("fact") if item.metadata.get("aop_source_id") == source_id)
        self.assertEqual(updated.id, original.id)
        self.assertIn("[REDACTED]", updated.body)
        self.assertNotIn("supersecret123", updated.body)
        self.assertTrue(any(event["event"] == "fact_updated" for event in self.storage.events()))

    def test_incomplete_contract_is_not_imported(self):
        self.project.write_text("# AOP — Incompleto\n\n## Contexto\nApenas contexto.", encoding="utf-8")
        self.assertFalse(validate_aop_file(self.project)["valid"])
        result = sync_aop_vault(self.vault, self.storage)
        self.assertEqual(result["imported"], 0)

    def test_invalid_contract_does_not_orphan_previously_synced_entities(self):
        first = sync_aop_vault(self.vault, self.storage)
        self.assertEqual(first["imported"], 4)
        before = {item.id: item.status for item in self.storage.list()}

        self.project.write_text("# AOP — Incompleto\n\n## Contexto\nEdição ainda não terminada.", encoding="utf-8")
        result = sync_aop_vault(self.vault, self.storage)

        self.assertTrue(result["orphan_scan_skipped"])
        self.assertEqual(result["orphaned"], 0)
        self.assertTrue(result["errors"])
        after = {item.id: item.status for item in self.storage.list()}
        self.assertEqual(after, before, "uma edição incompleta não pode desativar dados válidos")


if __name__ == "__main__":
    unittest.main()
