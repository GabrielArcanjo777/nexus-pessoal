"""Testes do registro de skills (agent/skill_registry.py).

Nenhuma skill é executada aqui: os testes só exercitam metadados e seleção.
"""
import unittest

from agent.skill_registry import DuplicateSkillError, Quality, SecurityStatus, Skill, SkillRegistry


def make(skill_id, **overrides):
    base = dict(
        id=skill_id,
        name=skill_id.title(),
        description=f"Capacidades de {skill_id}",
        version="1.0.0",
        domains=("dados",),
        tasks=("analisar-csv",),
        provenance="autoria própria",
        license="MIT",
        quality=Quality.TESTED,
        security=SecurityStatus.VERIFIED,
    )
    base.update(overrides)
    return Skill(**base)


class SelectionByDomainTests(unittest.TestCase):
    def test_returns_only_skills_from_requested_domain(self):
        registry = SkillRegistry([
            make("csv-basico", domains=("dados",), tasks=()),
            make("cabecalhos-http", domains=("redes",), tasks=()),
            make("sql-basico", domains=("dados", "banco"), tasks=()),
        ])
        selection = registry.select(domains=["dados"])
        self.assertEqual(set(selection.ids), {"csv-basico", "sql-basico"})
        self.assertNotIn("cabecalhos-http", selection.ids)

    def test_without_task_or_domain_selects_nothing(self):
        registry = SkillRegistry([make("a"), make("b", domains=("redes",))])
        selection = registry.select()
        self.assertEqual(selection.ids, ())
        self.assertEqual(selection.excluded, {})

    def test_task_match_ranks_above_domain_match(self):
        registry = SkillRegistry([
            make("so-dominio", domains=("dados",), tasks=()),
            make("tarefa-exata", domains=(), tasks=("analisar-csv",)),
        ])
        selection = registry.select(task="Analisar CSV", domains=["dados"], limit=1)
        self.assertEqual(selection.ids, ("tarefa-exata",))

    def test_limit_is_respected(self):
        registry = SkillRegistry(make(f"skill-{i}", family=f"fam-{i}") for i in range(4))
        self.assertEqual(len(registry.select(domains=["dados"], limit=2).skills), 2)


class LicenseAndProvenanceTests(unittest.TestCase):
    def test_skill_without_license_is_not_selected_and_marked_not_evaluated(self):
        registry = SkillRegistry([make("sem-licenca", license=None, quality=Quality.REVIEWED)])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ())
        self.assertIn("sem-licenca", selection.excluded)
        self.assertIn("licença", selection.excluded["sem-licenca"])
        self.assertEqual(registry.get("sem-licenca").quality, Quality.NOT_EVALUATED)

    def test_skill_without_provenance_is_not_selected(self):
        registry = SkillRegistry([make("sem-procedencia", provenance="  ", quality=Quality.REVIEWED)])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ())
        self.assertIn("procedência", selection.excluded["sem-procedencia"])
        self.assertEqual(registry.get("sem-procedencia").quality, Quality.NOT_EVALUATED)

    def test_rejected_security_is_never_selected(self):
        registry = SkillRegistry([make("insegura", security=SecurityStatus.REJECTED)])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ())
        self.assertIn("segurança", selection.excluded["insegura"])


class RedundancyTests(unittest.TestCase):
    def test_redundant_skills_of_same_family_enter_only_once(self):
        registry = SkillRegistry([
            make("resumo-a", family="resumo", quality=Quality.BASIC),
            make("resumo-b", family="resumo", quality=Quality.REVIEWED),
        ])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ("resumo-b",))
        self.assertIn("resumo-a", selection.excluded)
        self.assertIn("redundante", selection.excluded["resumo-a"])

    def test_duplicate_id_is_rejected_at_registration(self):
        registry = SkillRegistry([make("unica")])
        with self.assertRaises(DuplicateSkillError):
            registry.register(make("unica", version="2.0.0"))
        self.assertEqual(len(registry), 1)


class DependencyTests(unittest.TestCase):
    def test_missing_dependency_is_reported(self):
        registry = SkillRegistry([make("relatorio", depends_on=("parser-inexistente",))])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ("relatorio",))
        self.assertEqual(selection.missing_dependencies, {"relatorio": ("parser-inexistente",)})

    def test_present_dependency_is_loaded_before_dependent(self):
        registry = SkillRegistry([
            make("relatorio", depends_on=("parser",), tasks=()),
            make("parser", domains=("outro",), tasks=()),
        ])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ("parser", "relatorio"))
        self.assertEqual(selection.missing_dependencies, {})

    def test_unlicensed_dependency_blocks_dependent(self):
        registry = SkillRegistry([
            make("relatorio", depends_on=("parser",)),
            make("parser", license=None, domains=("outro",), tasks=()),
        ])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ())
        self.assertIn("parser", selection.excluded["relatorio"])

    def test_dependency_cycle_does_not_loop_forever(self):
        registry = SkillRegistry([
            make("ciclo-a", depends_on=("ciclo-b",)),
            make("ciclo-b", depends_on=("ciclo-a",)),
        ])
        selection = registry.select(domains=["dados"])
        self.assertEqual(selection.ids, ())
        self.assertTrue(selection.excluded)


class ToolsAndValidationTests(unittest.TestCase):
    def test_missing_required_tool_is_reported_when_availability_is_given(self):
        registry = SkillRegistry([make("com-ferramenta", required_tools=("sqlite", "pandoc"))])
        selection = registry.select(domains=["dados"], available_tools=["sqlite"])
        self.assertEqual(selection.ids, ("com-ferramenta",))
        self.assertEqual(selection.missing_tools, {"com-ferramenta": ("pandoc",)})

    def test_invalid_id_is_rejected(self):
        with self.assertRaises(ValueError):
            make("Nome Com Espaço")

    def test_domains_given_as_plain_string_are_rejected(self):
        with self.assertRaises(TypeError):
            make("dominio-string", domains="dados")

    def test_declared_quality_kept_when_license_and_provenance_present(self):
        self.assertEqual(make("ok", quality=Quality.REVIEWED).quality, Quality.REVIEWED)


if __name__ == "__main__":
    unittest.main()
