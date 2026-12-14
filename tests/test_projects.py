import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from agent.aop import parse_aop_file, sync_aop_vault
from agent.dashboard import handler
from agent.memory import MemoryService
from agent.storage import Storage


class ProjectRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name) / ".ai-agent"
        self.storage = Storage(root / "agent.db", root / "events.jsonl")
        self.service = MemoryService(self.storage)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_create_project_registers_first_class_entity(self):
        project = self.service.create_project(
            "Plataforma Web",
            "Aplicação principal e sua documentação.",
            "/workspace/plataforma-web",
        )
        self.assertEqual(project["slug"], "plataforma-web")
        self.assertEqual(project["title"], "Plataforma Web")
        self.assertEqual(project["description"], "Aplicação principal e sua documentação.")
        self.assertEqual(project["paths"], ["/workspace/plataforma-web"])
        self.assertEqual(project["source"], "workspace")
        entity = self.storage.get(project["id"])
        self.assertEqual(entity.kind, "project")
        self.assertEqual(entity.metadata["aop_project"], "plataforma-web")

    def test_project_resolves_for_context_and_memory(self):
        project = self.service.create_project("NEXUS Lab")
        self.assertEqual(self.service.resolve_project("nexus-lab")["id"], project["id"])
        self.service.remember("nexus-lab", "Decisão", "Usar planejamento central.", "tester")
        details = self.service.project_details("nexus-lab")
        self.assertEqual(details["counts"]["memory"], 1)
        self.assertEqual(details["items"][0]["title"], "Decisão")

    def test_create_project_uses_managed_markdown_as_canonical_aop_source(self):
        project = self.service.create_project(
            "Projeto Canônico", "Descrição rastreável.", "/workspace/canonico",
        )
        contract_path = (
            Path(self.tmp.name) / "vault" / "02 - Projetos"
            / "projeto-canonico" / "AOP.md"
        )
        self.assertTrue(contract_path.is_file())
        document = parse_aop_file(contract_path)
        self.assertTrue(document.validate()["valid"])
        self.assertEqual(document.meta["project"], "projeto-canonico")
        self.assertEqual(document.meta["aop_status"], "draft")
        self.assertEqual(document.meta["aop_version"], "1")
        self.assertEqual(document.meta["paths"], ["/workspace/canonico"])
        self.assertEqual(document.unknown_sections, [])

        entity = self.storage.get(project["id"])
        self.assertEqual(entity.metadata["aop_contract_status"], "draft")
        self.assertEqual(
            entity.metadata["source_file"],
            "02 - Projetos/projeto-canonico/AOP.md",
        )
        contract = self.service.get_contract(project["slug"])
        self.assertEqual(contract["status"], "draft")
        self.assertEqual(set(contract["sections"]), {
            "contexto", "responsabilidades", "requisitos", "hitl",
        })
        sections = self.storage.list("fact", scope="aop/projeto-canonico")
        self.assertEqual(len(sections), 4)
        for section in sections:
            self.assertEqual(section.metadata["contract_status"], "draft")
            self.assertEqual(section.metadata["aop_contract_version"], 1)
            self.assertEqual(section.metadata["review"], "pending_review")
            self.assertTrue(section.metadata["aop_source_id"])
            self.assertTrue(section.metadata["source_hash"])

        versions_before = {
            row.id: len(self.storage.versions(row.id)) for row in self.storage.list()
        }
        report = sync_aop_vault(Path(self.tmp.name) / "vault", self.storage)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["imported"], 0)
        self.assertEqual(report["updated"], 0)
        self.assertEqual(report["unchanged"], 4)
        self.assertEqual(len(self.service.projects()), 1)
        self.assertEqual(self.service.projects()[0]["id"], project["id"])
        self.assertEqual({
            row.id: len(self.storage.versions(row.id)) for row in self.storage.list()
        }, versions_before)

    def test_quarantined_mandatory_aop_section_blocks_agent_context(self):
        project = self.service.create_project("Projeto Seguro")
        fact = next(
            row for row in self.storage.list("fact", scope="aop/projeto-seguro")
            if row.metadata.get("aop_section") == "requisitos"
        )
        self.service.state.update(
            fact.id, metadata={**fact.metadata, "review": "quarantined", "injection_flags": ["teste"]},
        )
        contract = self.service.get_contract(project["slug"])
        self.assertEqual(contract["status"], "quarantined")
        self.assertEqual(contract["blocked_sections"], ["requisitos"])
        self.assertFalse(contract["safe_to_compile"])
        from agent.compiler import TaskContextCompiler
        with self.assertRaisesRegex(ValueError, "quarentena|bloqueado|revise"):
            TaskContextCompiler(self.service).compile(
                project["slug"], "Executar tarefa", max_tokens=10000, record_metric=False,
            )

    def test_edit_confirm_archive_and_restore_preserve_identity_and_history(self):
        project = self.service.create_project("Projeto Original")
        project_id = project["id"]
        with self.assertRaises(PermissionError):
            self.service.update_project(project["slug"], name="Sem autorização")

        updated = self.service.update_project(
            project["slug"], name="Projeto Renomeado", description="Descrição revisada.",
            path="/workspace/novo", project_type="software", sources=["fonte-a", "fonte-b"], human=True,
        )
        self.assertEqual(updated["id"], project_id)
        self.assertEqual(updated["slug"], "projeto-original")
        self.assertEqual(updated["name"], "Projeto Renomeado")
        self.assertEqual(updated["description"], "Descrição revisada.")
        self.assertEqual(updated["paths"], ["/workspace/novo"])
        self.assertEqual(updated["sources"], ["fonte-a", "fonte-b"])
        self.assertEqual(updated["project_type"], "software")

        contract = self.service.update_aop_section(
            updated["slug"], "requisitos",
            "### Critérios de aceite\n- Teste verificável e evidência registrada.",
            human=True,
        )
        self.assertIn("Teste verificável", contract["sections"]["requisitos"]["body"])
        self.assertEqual(contract["sections"]["requisitos"]["aop_contract_version"], 2)
        confirmed = self.service.confirm_aop(updated["slug"], human=True)
        self.assertEqual(confirmed["status"], "complete")
        self.assertEqual(confirmed["sections"]["requisitos"]["contract_status"], "confirmed")
        self.assertEqual(confirmed["sections"]["requisitos"]["aop_contract_version"], 3)
        contract_path = (
            Path(self.tmp.name) / "vault" / "02 - Projetos"
            / "projeto-original" / "AOP.md"
        )
        self.assertIn("Projeto Renomeado", contract_path.read_text(encoding="utf-8"))
        self.assertIn("Teste verificável", contract_path.read_text(encoding="utf-8"))

        archived = self.service.archive_project(updated["slug"], human=True, reason="aguardando")
        self.assertEqual(archived["id"], project_id)
        self.assertEqual(archived["status"], "archived")
        self.assertNotIn(project_id, {row["id"] for row in self.service.projects()})
        self.assertIn(project_id, {row["id"] for row in self.service.projects(include_archived=True)})
        self.assertTrue(contract_path.is_file())
        restored = self.service.restore_project(updated["slug"], human=True)
        self.assertEqual(restored["id"], project_id)
        self.assertEqual(restored["status"], "active")
        self.assertEqual(self.service.get_contract(updated["slug"])["status"], "complete")
        self.assertGreater(len(self.storage.versions(project_id)), 1)

    def test_administrative_projects_never_leak_between_memory_scopes(self):
        self.service.create_project("Projeto Alfa", "Conteúdo exclusivo Alfa.")
        self.service.create_project("Projeto Beta", "SEGREDO-BETA", "/caminho/beta")
        hits = self.service.search("Projeto Beta SEGREDO-BETA", project="projeto-alfa", limit=50)
        self.assertFalse(any(hit["kind"] == "project" for hit in hits))
        self.assertFalse(any(hit["scope"].startswith("aop/projeto-beta") for hit in hits))
        self.assertFalse(any("SEGREDO-BETA" in hit["body"] for hit in hits))

        from agent.compiler import TaskContextCompiler
        package = TaskContextCompiler(self.service).compile(
            "projeto-alfa", "Investigar o projeto em contexto", max_tokens=10000, record_metric=False,
        )
        self.assertEqual(package["project"]["slug"], "projeto-alfa")
        self.assertNotIn("SEGREDO-BETA", str(package["sections"]))

    def test_external_vault_remains_the_canonical_root_when_configured(self):
        external = Path(self.tmp.name) / "vault-externo"
        service = MemoryService(self.storage, external)
        project = service.create_project("Projeto Externo")
        self.assertTrue((
            external / "02 - Projetos" / "projeto-externo" / "AOP.md"
        ).is_file())
        self.assertFalse((Path(self.tmp.name) / "vault").exists())
        self.assertEqual(project["id"], self.storage.list("project")[0].id)

    def test_duplicate_slug_is_rejected(self):
        self.service.create_project("Plataforma Web")
        with self.assertRaisesRegex(ValueError, "Já existe"):
            self.service.create_project("Plataforma-Web")

    def test_project_can_be_enriched_by_aop_without_becoming_a_duplicate(self):
        created = self.service.state.create(
            "project", "Projeto Integrado", "",
            scope="global", origin="user", status="active",
            metadata={"project_slug": "projeto-integrado"},
        )
        self.service.state.create(
            "task", "AOP: Projeto Integrado", "Contrato sincronizado.",
            origin="aop",
            metadata={
                "aop_project": "projeto-integrado",
                "aop_title": "Projeto Integrado (Contrato)",
                "paths": ["/repos/projeto-integrado"],
                "aliases": ["integrado"],
            },
        )
        projects = self.service.projects()
        self.assertEqual(len([p for p in projects if p["slug"] == "projeto-integrado"]), 1)
        self.assertEqual(projects[0]["id"], created.id)
        self.assertEqual(projects[0]["paths"], ["/repos/projeto-integrado"])
        self.assertEqual(projects[0]["task_id"], "TASK-001")

    def test_sync_adopts_legacy_starter_sections_without_duplication(self):
        project = self.service.state.create(
            "project", "Projeto Legado", "Criado antes do Vault gerenciado.",
            scope="global", origin="user", status="active",
            metadata={
                "project_slug": "projeto-legado",
                "aop_project": "projeto-legado",
                "project_type": "workspace",
            },
        )
        for section in ("contexto", "responsabilidades", "requisitos", "hitl"):
            self.service.state.create(
                "fact", f"AOP · {section}", "Conteúdo anterior.",
                scope="aop/projeto-legado", origin="nexus:aop-template",
                metadata={"aop_project": "projeto-legado", "aop_section": section},
            )
        vault = Path(self.tmp.name) / "vault"
        contract = vault / "02 - Projetos" / "projeto-legado" / "AOP.md"
        contract.parent.mkdir(parents=True)
        contract.write_text(
            "---\nproject: projeto-legado\naop_status: draft\naop_version: 1\n---\n"
            "# AOP — Projeto Legado\n\n"
            "## Contexto\nContexto canônico.\n\n"
            "## Responsabilidades\nLimites: não executar ações externas.\n\n"
            "## Requisitos\nCritério de aceite e verificação humana.\n\n"
            "## Supervisão humana (HITL)\nAprovação humana obrigatória.\n",
            encoding="utf-8",
        )
        ids_before = {row.id for row in self.storage.list("fact")}
        sync_aop_vault(vault, self.storage)
        facts = self.storage.list("fact", scope="aop/projeto-legado")
        self.assertEqual(len(facts), 4)
        self.assertEqual({row.id for row in facts}, ids_before)
        self.assertEqual(len(self.storage.list("project")), 1)
        self.assertEqual(self.storage.list("project")[0].id, project.id)
        self.assertTrue(all(row.metadata.get("aop_source_id") for row in facts))
        second = sync_aop_vault(vault, self.storage)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(second["unchanged"], 4)


class ProjectApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name) / ".ai-agent"
        self.storage = Storage(root / "agent.db", root / "events.jsonl")
        self.token = "project-tests-csrf-token"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler(self.storage, csrf_token=self.token),
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.tmp.cleanup()

    def post(self, payload, token=True, path="/api/projects"):
        headers = {
            "Content-Type": "application/json",
            "Origin": self.base,
        }
        if token:
            headers["X-Nexus-CSRF"] = self.token
        request = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_create_list_and_read_project_via_http(self):
        status, created = self.post({
            "name": "Projeto da Área",
            "description": "Projeto compartilhado.",
            "path": "/tmp/projeto-area",
        })
        self.assertEqual(status, 201)
        self.assertEqual(created["slug"], "projeto-da-area")

        with urlopen(self.base + "/api/projects", timeout=5) as response:
            projects = json.loads(response.read())
        self.assertEqual([p["slug"] for p in projects], ["projeto-da-area"])

        with urlopen(self.base + "/api/projects/projeto-da-area", timeout=5) as response:
            details = json.loads(response.read())
        self.assertEqual(details["project"]["id"], created["id"])
        self.assertEqual(details["total_items"], 4)
        self.assertEqual(details["counts"], {"fact": 4})
        self.assertEqual(details["aop"]["status"], "draft")
        self.assertEqual(set(details["aop"]["sections"]), {
            "contexto", "responsabilidades", "requisitos", "hitl",
        })
        for section in details["aop"]["sections"].values():
            self.assertEqual(section["contract_status"], "draft")
            self.assertEqual(section["review"], "pending_review")
            self.assertTrue(section["source"])
            self.assertTrue(section["source_hash"])
        self.assertTrue((
            Path(self.tmp.name) / "vault" / "02 - Projetos"
            / "projeto-da-area" / "AOP.md"
        ).is_file())

    def test_project_edit_archive_and_restore_via_http(self):
        status, created = self.post({"name": "Projeto HTTP"})
        self.assertEqual(status, 201)
        slug = created["slug"]
        status, updated = self.post(
            {"description": "Descrição editada."},
            path=f"/api/projects/{slug}/update",
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["description"], "Descrição editada.")
        status, _ = self.post({}, path=f"/api/projects/{slug}/archive")
        self.assertEqual(status, 200)
        status, _ = self.post({}, path=f"/api/projects/{slug}/restore")
        self.assertEqual(status, 200)
        with urlopen(self.base + f"/api/projects/{slug}", timeout=5) as response:
            restored = json.loads(response.read())
        self.assertEqual(restored["project"]["id"], created["id"])
        status, _ = self.post(
            {"section": "requisitos", "body": "Critério verificável."},
            token=False, path=f"/api/projects/{slug}/aop",
        )
        self.assertEqual(status, 403)

    def test_project_creation_requires_csrf_and_valid_name(self):
        status, body = self.post({"name": "Sem CSRF"}, token=False)
        self.assertEqual(status, 403)
        status, body = self.post({"name": " "})
        self.assertEqual(status, 400)
        self.assertIn("nome", body["error"].lower())


if __name__ == "__main__":
    unittest.main()
