"""Testes do Capability Hub (agent/capability_hub.py).

Nenhum teste faz chamada de rede, executa comando ou lê variáveis de ambiente.
"""
import dataclasses
import os
import unittest

from agent import capability_hub as hub_module
from agent.capability_hub import (
    Auth,
    CapabilityHub,
    ConnectionState,
    Integration,
    Kind,
    Permission,
    plan_task,
)


def make(**overrides):
    base = dict(
        id="docs-mcp",
        name="Servidor MCP de documentos",
        kind=Kind.MCP,
        description="Lê documentos locais do vault.",
        capabilities=frozenset({"ler_documentos"}),
        auth=Auth.LOCAL,
        permissions=frozenset({Permission.FILES_READ}),
        license="MIT",
        cost="nenhum",
    )
    base.update(overrides)
    return Integration(**base)


class RegistryTests(unittest.TestCase):
    def test_registrar_nao_altera_estado_de_conexao(self):
        hub = CapabilityHub()
        hub.register(make())
        self.assertEqual(hub.state("docs-mcp"), ConnectionState.NOT_CONNECTED)

    def test_reregistrar_mantem_estado_e_atualiza_descricao(self):
        hub = CapabilityHub()
        hub.register(make())
        hub.register(make(description="Nova descrição."))
        self.assertEqual(hub.state("docs-mcp"), ConnectionState.NOT_CONNECTED)
        self.assertEqual(hub.get("docs-mcp").description, "Nova descrição.")
        self.assertEqual(len(hub), 1)

    def test_registro_rejeita_objeto_que_nao_e_integracao(self):
        with self.assertRaises(TypeError):
            CapabilityHub().register({"id": "x"})

    def test_integracao_sem_id_ou_capacidade_e_rejeitada(self):
        with self.assertRaises(ValueError):
            make(id="  ")
        with self.assertRaises(ValueError):
            make(capabilities=frozenset())

    def test_integracao_e_imutavel(self):
        integration = make()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            integration.license = "GPL"  # type: ignore[misc]


class LicenseTests(unittest.TestCase):
    def test_integracao_sem_licenca_fica_marcada_como_nao_avaliada(self):
        integration = make(license=None)
        self.assertEqual(integration.license_status, "não avaliada")

    def test_licenca_em_branco_tambem_conta_como_nao_avaliada(self):
        self.assertEqual(make(license="   ").license_status, "não avaliada")

    def test_plano_sinaliza_licenca_nao_avaliada_sem_bloquear(self):
        hub = CapabilityHub()
        hub.register(make(license=None))
        plan = plan_task(hub, "ler docs", {"ler_documentos"}, granted_permissions={Permission.FILES_READ})
        self.assertEqual(len(plan.suggested), 1)
        self.assertIn("licença não avaliada", plan.suggested[0].warnings)


class WriteApprovalTests(unittest.TestCase):
    def setUp(self):
        self.hub = CapabilityHub()
        self.hub.register(
            make(
                id="obsidian-escrita",
                capabilities=frozenset({"ler_documentos", "gravar_notas"}),
                permissions=frozenset({Permission.FILES_READ, Permission.FILES_WRITE}),
            )
        )

    def test_escrita_concedida_sem_aprovacao_explicita_nao_e_sugerida(self):
        plan = plan_task(
            self.hub,
            "salvar resumo",
            {"gravar_notas"},
            granted_permissions={Permission.FILES_READ, Permission.FILES_WRITE},
        )
        self.assertEqual(plan.suggested, ())
        self.assertEqual(len(plan.blocked), 1)
        self.assertIn("escrita exige aprovação explícita desta integração", plan.blocked[0].reasons)

    def test_escrita_sem_concessao_geral_e_bloqueada_mesmo_com_aprovacao(self):
        plan = plan_task(
            self.hub,
            "salvar resumo",
            {"gravar_notas"},
            granted_permissions={Permission.FILES_READ},
            approved_write_ids={"obsidian-escrita"},
        )
        self.assertEqual(plan.suggested, ())
        self.assertIn("falta permissão: arquivos_escrita", plan.blocked[0].reasons)

    def test_escrita_com_concessao_e_aprovacao_explicita_e_sugerida(self):
        plan = plan_task(
            self.hub,
            "salvar resumo",
            {"gravar_notas"},
            granted_permissions={Permission.FILES_READ, Permission.FILES_WRITE},
            approved_write_ids={"obsidian-escrita"},
        )
        self.assertEqual([s.integration_id for s in plan.suggested], ["obsidian-escrita"])
        self.assertEqual(plan.blocked, ())

    def test_aprovacao_de_outra_integracao_nao_vale_para_esta(self):
        plan = plan_task(
            self.hub,
            "salvar resumo",
            {"gravar_notas"},
            granted_permissions={Permission.FILES_READ, Permission.FILES_WRITE},
            approved_write_ids={"outra-integracao"},
        )
        self.assertEqual(plan.suggested, ())


class PlanTaskTests(unittest.TestCase):
    def test_credencial_ausente_bloqueia_sem_ler_ambiente(self):
        hub = CapabilityHub()
        hub.register(make(id="github", capabilities=frozenset({"issues"}), auth=Auth.API_KEY,
                          permissions=frozenset({Permission.NETWORK}), credential="GITHUB_TOKEN"))
        previous = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "valor-de-teste-nao-deve-ser-lido"
        try:
            plan = plan_task(hub, "listar issues", {"issues"}, granted_permissions={Permission.NETWORK})
        finally:
            if previous is None:
                del os.environ["GITHUB_TOKEN"]
            else:
                os.environ["GITHUB_TOKEN"] = previous
        self.assertEqual(plan.suggested, ())
        self.assertIn("falta credencial: GITHUB_TOKEN", plan.blocked[0].reasons)

    def test_credencial_informada_pelo_chamador_libera_a_integracao(self):
        hub = CapabilityHub()
        hub.register(make(id="github", capabilities=frozenset({"issues"}), auth=Auth.API_KEY,
                          permissions=frozenset({Permission.NETWORK}), credential="GITHUB_TOKEN"))
        plan = plan_task(hub, "listar issues", {"issues"},
                         granted_permissions={Permission.NETWORK},
                         available_credentials={"GITHUB_TOKEN"})
        self.assertEqual([s.integration_id for s in plan.suggested], ["github"])

    def test_falta_de_permissao_de_leitura_bloqueia(self):
        hub = CapabilityHub()
        hub.register(make())
        plan = plan_task(hub, "ler docs", {"ler_documentos"})
        self.assertEqual(plan.suggested, ())
        self.assertIn("falta permissão: arquivos_leitura", plan.blocked[0].reasons)

    def test_ordena_por_quantidade_de_capacidades_cobertas(self):
        hub = CapabilityHub()
        hub.register(make(id="a", capabilities=frozenset({"x"})))
        hub.register(make(id="b", capabilities=frozenset({"x", "y"})))
        plan = plan_task(hub, "t", {"x", "y"}, granted_permissions={Permission.FILES_READ})
        self.assertEqual([s.integration_id for s in plan.suggested], ["b", "a"])

    def test_capacidade_sem_nenhuma_integracao_aparece_como_desconhecida(self):
        hub = CapabilityHub()
        hub.register(make())
        plan = plan_task(hub, "t", {"ler_documentos", "gerar_video"}, granted_permissions={Permission.FILES_READ})
        self.assertEqual(plan.unknown_capabilities, ("gerar_video",))

    def test_integracao_sem_relacao_com_a_tarefa_nao_aparece(self):
        hub = CapabilityHub()
        hub.register(make())
        plan = plan_task(hub, "t", {"outra"}, granted_permissions={Permission.FILES_READ})
        self.assertEqual(plan.suggested, ())
        self.assertEqual(plan.blocked, ())

    def test_planejar_nao_altera_estado_de_conexao(self):
        hub = CapabilityHub()
        hub.register(make())
        plan_task(hub, "t", {"ler_documentos"}, granted_permissions={Permission.FILES_READ})
        self.assertEqual(hub.state("docs-mcp"), ConnectionState.NOT_CONNECTED)

    def test_custo_desconhecido_gera_aviso(self):
        hub = CapabilityHub()
        hub.register(make(cost=None))
        plan = plan_task(hub, "t", {"ler_documentos"}, granted_permissions={Permission.FILES_READ})
        self.assertIn("custo não informado", plan.suggested[0].warnings)


class ModuleBoundaryTests(unittest.TestCase):
    def test_modulo_nao_importa_rede_processos_nem_ambiente(self):
        names = set(vars(hub_module))
        for forbidden in ("os", "socket", "subprocess", "urllib", "http", "requests"):
            self.assertNotIn(forbidden, names)


if __name__ == "__main__":
    unittest.main()
