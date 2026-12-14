"""Testes da Domain Intelligence. Nenhum teste faz chamada de rede nem executa ferramenta."""
import unittest

from agent.domain_intelligence import (
    INDEFINIDO,
    DomainRegistry,
    DomainSpec,
    build_default_registry,
    identify_domains,
)


class IdentificacaoTests(unittest.TestCase):
    def setUp(self):
        self.registro = build_default_registry()

    def test_dashboard_indica_analytics_e_ux(self):
        resultado = identify_domains("Criar um dashboard de vendas com boa usabilidade", self.registro)
        ids = [m.domain_id for m in resultado.domains]
        self.assertIn("data_analytics", ids)
        self.assertIn("ux_ui", ids)
        termos_analytics = next(m.terms for m in resultado.domains if m.domain_id == "data_analytics")
        self.assertIn("dashboard", termos_analytics)
        termos_ux = next(m.terms for m in resultado.domains if m.domain_id == "ux_ui")
        self.assertIn("usabilidade", termos_ux)

    def test_objetivo_sem_termos_conhecidos_devolve_indefinido(self):
        resultado = identify_domains("Preciso organizar o jantar de sábado com a família", self.registro)
        self.assertEqual(resultado.label, INDEFINIDO)
        self.assertTrue(resultado.indefinido)
        self.assertEqual(resultado.domains, [])

    def test_texto_vazio_ou_nulo_devolve_indefinido(self):
        self.assertEqual(identify_domains("", self.registro).label, INDEFINIDO)
        self.assertEqual(identify_domains(None, self.registro).label, INDEFINIDO)

    def test_casamento_e_por_termo_inteiro_nao_substring(self):
        # "ui" não deve casar dentro de "quiser"; "rede" não deve casar dentro de "credenciais".
        resultado = identify_domains("Eu quiser ver as credenciais do time", self.registro)
        self.assertEqual(resultado.label, INDEFINIDO)

    def test_acentos_sao_ignorados(self):
        resultado = identify_domains("Análise de dados de retenção de clientes", self.registro)
        self.assertEqual(resultado.label, "data_analytics")
        self.assertIn("retencao", resultado.domains[0].terms)

    def test_label_e_o_domino_com_mais_termos(self):
        resultado = identify_domains("pipeline de dados ETL com schema versionado", self.registro)
        self.assertEqual(resultado.label, "engenharia_dados")
        self.assertEqual(resultado.domains[0].domain_id, "engenharia_dados")

    def test_resultado_serializa_com_termos_que_justificaram(self):
        dados = identify_domains("auditoria de segurança e vulnerabilidade", self.registro).to_dict()
        self.assertEqual(dados["label"], "ciberseguranca")
        self.assertIn("seguranca", dados["domains"][0]["terms"])


class RegistroTests(unittest.TestCase):
    def test_todos_os_dominios_pedidos_estao_registrados(self):
        registro = build_default_registry()
        esperados = {
            "desenvolvimento_software", "engenharia_dados", "data_analytics", "bi",
            "redes_infraestrutura", "ciberseguranca", "ux_ui", "automacao",
            "pesquisa_tecnica", "documentacao", "gestao_projetos", "ia",
        }
        self.assertEqual(set(registro.ids()), esperados)

    def test_cada_dominio_tem_criterios_ferramentas_skills_e_verificacao(self):
        for spec in build_default_registry():
            with self.subTest(dominio=spec.id):
                self.assertTrue(spec.quality_criteria)
                self.assertTrue(spec.recommended_tools)
                self.assertTrue(spec.reference_skills)
                self.assertTrue(spec.verification_procedures)

    def test_criterios_de_um_dominio_nao_aparecem_em_outro(self):
        registro = build_default_registry()
        for spec in registro:
            outros = [o for o in registro if o.id != spec.id]
            for criterio in spec.quality_criteria:
                with self.subTest(dominio=spec.id, criterio=criterio):
                    for outro in outros:
                        self.assertNotIn(criterio, outro.quality_criteria)
                        self.assertNotIn(criterio, outro.verification_procedures)

    def test_dominio_novo_e_reconhecido_sem_mudar_a_funcao(self):
        registro = build_default_registry()
        registro.register(DomainSpec(
            id="governanca_dados_teste",
            name="Governança de dados (teste)",
            signals=("catalogo de dados", "governanca de dados"),
            quality_criteria=("Dono de cada conjunto de dados identificado",),
            recommended_tools=("catálogo de dados",),
            reference_skills=("exemplo-de-skill",),
            verification_procedures=("Conferir se todo conjunto tem dono",),
        ))
        resultado = identify_domains("Montar um catalogo de dados da empresa", registro)
        self.assertEqual(resultado.label, "governanca_dados_teste")
        self.assertEqual(resultado.domains[0].terms, ["catalogo de dados"])

    def test_dominio_novo_nao_entra_no_registro_padrao(self):
        registro = build_default_registry()
        registro.register(DomainSpec(
            id="dominio_isolado_teste", name="Isolado", signals=("termo isolado xyz",),
            quality_criteria=("Critério isolado",), verification_procedures=("Verificação isolada",),
        ))
        self.assertNotIn("dominio_isolado_teste", build_default_registry().ids())
        self.assertEqual(identify_domains("termo isolado xyz", build_default_registry()).label, INDEFINIDO)

    def test_id_duplicado_e_recusado(self):
        registro = DomainRegistry()
        spec = DomainSpec(id="x", name="X", signals=("x",), quality_criteria=("c",),
                          verification_procedures=("v",))
        registro.register(spec)
        with self.assertRaises(ValueError):
            registro.register(spec)

    def test_spec_invalido_e_recusado(self):
        with self.assertRaises(ValueError):
            DomainSpec(id="Com Maiuscula", name="N", signals=("s",), quality_criteria=("c",),
                       verification_procedures=("v",))
        with self.assertRaises(ValueError):
            DomainSpec(id="sem_sinais", name="N", signals=(), quality_criteria=("c",),
                       verification_procedures=("v",))
        with self.assertRaises(ValueError):
            DomainSpec(id="sem_criterio", name="N", signals=("s",), quality_criteria=(),
                       verification_procedures=("v",))


if __name__ == "__main__":
    unittest.main()
