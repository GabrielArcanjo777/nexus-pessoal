"""Testes do Skill Composer com dublês de registro e de fonte de instruções.

Nenhum teste importa o registro real (branch feat/skill-registry): o composer
recebe o registro por injeção e só depende da interface mínima declarada em
``agent.skill_composer``.
"""

import unittest
from dataclasses import dataclass, field

from agent.skill_composer import (
    SkillComposer,
    estimate_tokens,
    extract_directives,
    infer_domains,
)


@dataclass(frozen=True)
class FakeSkill:
    id: str
    name: str = ""
    version: str = "1.0.0"
    domains: tuple = ()
    tasks: tuple = ()
    depends_on: tuple = ()
    required_tools: tuple = ()
    license: str | None = "MIT"
    security: str = "verified"
    family: str | None = None
    conflicts_with: tuple = ()


@dataclass
class FakeSelection:
    skills: tuple = ()
    missing_dependencies: dict = field(default_factory=dict)
    missing_tools: dict = field(default_factory=dict)
    excluded: dict = field(default_factory=dict)


class FakeRegistry:
    """Seleciona por domínio, sem filtrar licença nem segurança: o composer tem de filtrar."""

    def __init__(self, skills):
        self._skills = {s.id: s for s in skills}
        self.select_calls = []

    def get(self, skill_id):
        return self._skills.get(skill_id)

    def select(self, *, task=None, domains=(), available_tools=None, limit=5):
        self.select_calls.append((task, tuple(domains)))
        wanted = set(domains)
        chosen = tuple(s for s in self._skills.values() if wanted & set(s.domains))[:limit]
        return FakeSelection(skills=chosen)


class FakeInstructions:
    def __init__(self, texts):
        self.texts = dict(texts)
        self.loaded = []

    def load_instructions(self, skill_id):
        self.loaded.append(skill_id)
        return self.texts.get(skill_id, f"Instruções próprias da skill {skill_id}.")


def make(skills, texts=None, **kwargs):
    registry = FakeRegistry(skills)
    source = FakeInstructions(texts or {})
    return SkillComposer(registry, source, **kwargs), registry, source


class ComposerTests(unittest.TestCase):
    def test_conflicting_instructions_are_reported_not_resolved(self):
        skills = [
            FakeSkill("py-style", domains=("scripting",)),
            FakeSkill("legacy-style", domains=("scripting",)),
        ]
        texts = {
            "py-style": "Sempre use tabs para indentação.\nDocumente cada função.",
            "legacy-style": "- Nunca use tabs para indentação.",
        }
        composer, _, _ = make(skills, texts)
        result = composer.compose("script de automação", domains=["scripting"])

        self.assertEqual({"py-style", "legacy-style"}, set(result.ids))
        self.assertEqual(1, len(result.conflicts))
        conflict = result.conflicts[0]
        self.assertEqual({"py-style", "legacy-style"}, {conflict.skill_a, conflict.skill_b})
        self.assertEqual("instrucao", conflict.kind)
        self.assertIn("tabs para indentacao", conflict.detail)
        self.assertFalse(result.ready)

    def test_declared_conflict_is_reported(self):
        skills = [
            FakeSkill("a", domains=("ux",), conflicts_with=("b",)),
            FakeSkill("b", domains=("ux",)),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("tela", domains=["ux"])
        self.assertEqual(["declarado"], [c.kind for c in result.conflicts])

    def test_repeated_skill_enters_once(self):
        shared = FakeSkill("charts", domains=("visualization", "data-analysis"))
        composer, _, source = make([shared])
        result = composer.compose("painel", domains=["data-analysis", "visualization"])

        self.assertEqual(("charts",), result.ids)
        self.assertEqual(["charts"], source.loaded)

    def test_same_family_is_redundant(self):
        skills = [
            FakeSkill("plot-a", domains=("visualization",), family="plotting"),
            FakeSkill("plot-b", domains=("visualization",), family="plotting"),
        ]
        composer, _, source = make(skills)
        result = composer.compose("gráfico", domains=["visualization"])
        self.assertEqual(("plot-a",), result.ids)
        self.assertEqual("plot-a", result.redundant["plot-b"])
        self.assertNotIn("plot-b", source.loaded)

    def test_identical_instructions_are_redundant(self):
        skills = [FakeSkill("x", domains=("ux",)), FakeSkill("y", domains=("ux",))]
        composer, _, _ = make(skills, {"x": "Use contraste alto.", "y": "use  contraste alto."})
        result = composer.compose("tela", domains=["ux"])
        self.assertEqual(("x",), result.ids)
        self.assertEqual("x", result.redundant["y"])

    def test_missing_dependency_blocks_entry_and_is_reported(self):
        skills = [
            FakeSkill("stats", domains=("statistics",), depends_on=("numpy-basics",)),
            FakeSkill("viz", domains=("visualization",)),
        ]
        composer, _, source = make(skills)
        result = composer.compose("painel", domains=["statistics", "visualization"])

        self.assertEqual(("viz",), result.ids)
        self.assertEqual(("numpy-basics",), result.missing_dependencies["stats"])
        self.assertIn("dependência", result.excluded["stats"])
        self.assertNotIn("stats", source.loaded)

    def test_present_dependency_is_composed_first_with_reason(self):
        skills = [
            FakeSkill("stats", domains=("statistics",), depends_on=("numpy-basics",)),
            FakeSkill("numpy-basics", domains=("python",)),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("análise", domains=["statistics"])
        self.assertEqual(("numpy-basics", "stats"), result.ids)
        self.assertIn("dependência de stats", result.skills[0].reason)

    def test_dependency_without_license_blocks_dependent(self):
        skills = [
            FakeSkill("stats", domains=("statistics",), depends_on=("dep",)),
            FakeSkill("dep", domains=("python",), license=None),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("análise", domains=["statistics"])
        self.assertEqual((), result.ids)
        self.assertIn("dep", result.excluded["stats"])

    def test_skill_without_license_never_enters(self):
        skills = [
            FakeSkill("free", domains=("ux",)),
            FakeSkill("unlicensed", domains=("ux",), license=None),
            FakeSkill("blank-license", domains=("ux",), license="  "),
        ]
        composer, _, source = make(skills)
        result = composer.compose("tela", domains=["ux"])
        self.assertEqual(("free",), result.ids)
        self.assertIn("licença", result.excluded["unlicensed"])
        self.assertIn("licença", result.excluded["blank-license"])
        self.assertEqual(["free"], source.loaded)

    def test_skill_without_security_verification_never_enters(self):
        skills = [
            FakeSkill("ok", domains=("security",)),
            FakeSkill("unverified", domains=("security",), security="not_verified"),
            FakeSkill("rejected", domains=("security",), security="rejected"),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("auditoria", domains=["security"])
        self.assertEqual(("ok",), result.ids)
        self.assertIn("segurança", result.excluded["unverified"])
        self.assertIn("segurança", result.excluded["rejected"])

    def test_same_task_with_different_registry_gives_different_composition(self):
        task = "dashboard de vendas"
        reg_a = [
            FakeSkill("pandas-eda", domains=("data-analysis",)),
            FakeSkill("matplotlib-viz", domains=("visualization",)),
        ]
        reg_b = [
            FakeSkill("sql-eda", domains=("data-analysis",)),
            FakeSkill("stats-tests", domains=("statistics",)),
            FakeSkill("ux-layout", domains=("ux",)),
        ]
        first, _, _ = make(reg_a)
        second, _, _ = make(reg_b)
        a = first.compose(task)
        b = second.compose(task)
        self.assertEqual({"pandas-eda", "matplotlib-viz"}, set(a.ids))
        self.assertEqual({"sql-eda", "stats-tests", "ux-layout"}, set(b.ids))
        self.assertNotEqual(a.ids, b.ids)

    def test_different_tasks_with_same_registry_give_different_composition(self):
        registry = [
            FakeSkill("eda", domains=("data-analysis",)),
            FakeSkill("viz", domains=("visualization",)),
            FakeSkill("net", domains=("networking",)),
            FakeSkill("ps", domains=("scripting",)),
            FakeSkill("docs", domains=("documentation",)),
        ]
        composer, _, _ = make(registry)
        dash = composer.compose("criar um dashboard de métricas")
        net = composer.compose("script de diagnóstico de rede")
        self.assertEqual({"eda", "viz"}, set(dash.ids))
        self.assertEqual({"net", "ps", "docs"}, set(net.ids))

    def test_token_cost_is_summed_and_respects_ceiling(self):
        skills = [
            FakeSkill("a", domains=("ux",)),
            FakeSkill("b", domains=("ux",)),
            FakeSkill("c", domains=("ux",)),
        ]
        texts = {"a": "a" * 400, "b": "b" * 400, "c": "c" * 400}  # 100 tokens cada
        composer, _, _ = make(skills, texts)

        unlimited = composer.compose("tela", domains=["ux"])
        self.assertEqual(300, unlimited.total_tokens)
        self.assertEqual(300, sum(s.tokens for s in unlimited.skills))

        capped = composer.compose("tela", domains=["ux"], token_budget=250)
        self.assertEqual(("a", "b"), capped.ids)
        self.assertEqual(200, capped.total_tokens)
        self.assertLessEqual(capped.total_tokens, 250)
        self.assertIn("teto", capped.excluded["c"])

    def test_metadata_estimate_avoids_loading_over_budget(self):
        class EstimatingSource(FakeInstructions):
            def instruction_tokens(self, skill_id):
                return 100

        skills = [FakeSkill("a", domains=("ux",)), FakeSkill("b", domains=("ux",))]
        source = EstimatingSource({"a": "a" * 400, "b": "b" * 400})
        composer = SkillComposer(FakeRegistry(skills), source)
        result = composer.compose("tela", domains=["ux"], token_budget=150)
        self.assertEqual(("a",), result.ids)
        self.assertEqual(["a"], source.loaded)

    def test_only_selected_skills_instructions_are_loaded(self):
        skills = [FakeSkill(f"s{i}", domains=("other",)) for i in range(10)]
        skills.append(FakeSkill("wanted", domains=("ux",)))
        composer, _, source = make(skills)
        result = composer.compose("tela", domains=["ux"])
        self.assertEqual(("wanted",), result.ids)
        self.assertEqual(["wanted"], source.loaded)
        self.assertEqual(("wanted",), result.loaded_ids)

    def test_reasons_tools_and_versions_are_reported(self):
        skills = [
            FakeSkill("net", name="Redes", version="2.1.0", domains=("networking",),
                      required_tools=("ping", "traceroute")),
            FakeSkill("ps", domains=("scripting",), required_tools=("powershell", "ping")),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("script de diagnóstico de rede")
        by_id = {s.id: s for s in result.skills}
        self.assertIn("networking", by_id["net"].reason)
        self.assertEqual("2.1.0", by_id["net"].version)
        self.assertEqual(("ping", "traceroute", "powershell"), result.tools)

    def test_missing_tool_blocks_entry(self):
        skills = [
            FakeSkill("net", domains=("networking",), required_tools=("nmap",)),
            FakeSkill("ps", domains=("networking",), required_tools=("ping",)),
        ]
        composer, _, _ = make(skills)
        result = composer.compose("diagnóstico", domains=["networking"], available_tools=["ping"])
        self.assertEqual(("ps",), result.ids)
        self.assertIn("nmap", result.excluded["net"])

    def test_task_without_criterion_yields_empty_composition(self):
        composer, registry, source = make([FakeSkill("x", domains=("ux",))])
        result = composer.compose("   ")
        self.assertEqual((), result.ids)
        self.assertEqual([], source.loaded)
        self.assertEqual([], registry.select_calls)

    def test_invalid_budget_is_rejected(self):
        composer, _, _ = make([])
        with self.assertRaises(ValueError):
            composer.compose("tela", domains=["ux"], token_budget=0)


class HelperTests(unittest.TestCase):
    def test_infer_domains_for_examples(self):
        self.assertEqual(
            ("data-analysis", "statistics", "visualization", "ux"),
            infer_domains("Criar um dashboard"),
        )
        self.assertEqual(
            ("networking", "scripting", "diagnostics", "security", "documentation"),
            infer_domains("Escrever script de diagnóstico de rede"),
        )

    def test_extract_directives(self):
        directives = extract_directives("Sempre use tabs.\nNão use emojis!\nTexto livre.")
        self.assertIn(("+", "tabs"), directives)
        self.assertIn(("-", "emojis"), directives)
        self.assertEqual(2, len(directives))

    def test_estimate_tokens(self):
        self.assertEqual(0, estimate_tokens(""))
        self.assertEqual(1, estimate_tokens("abc"))
        self.assertEqual(100, estimate_tokens("x" * 400))


if __name__ == "__main__":
    unittest.main()
