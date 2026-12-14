"""Central de Integrações: estados, cofre, autorização, uso, limites e isolamento.

Todos os valores são fictícios. Nenhum teste faz chamada de rede: os conectores
são substituídos por duplas que devolvem respostas fixas ou falhas controladas.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path

from agent.integration_center import (
    IntegrationCenter,
    IntegrationError,
    IntegrationOrchestrator,
    IntegrationState,
    SecretVault,
    VaultUnavailable,
)
from agent.integration_connectors import (
    BaseConnector,
    ConnectorError,
    ConnectorManifest,
    ConnectorResponse,
)
from agent.storage import Storage

CHAVE = base64.urlsafe_b64encode(b"m" * 32).decode()


class FakeConnector(BaseConnector):
    """Conector de teste: comportamento controlável por instância."""

    def __init__(self, provider="fake", *, requires_secret=True, write=True, fail=None):
        super().__init__(None)
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []
        operations = {"read_op"} | ({"write_op"} if write else set())
        self.manifest = ConnectorManifest(
            provider=provider, name=f"Conector {provider}", category="teste",
            description="Conector de teste.", auth_method="api_key",
            capabilities=frozenset({"text"}),
            required_config=("endpoint",) if requires_secret else (),
            optional_config=("default_model",),
            permissions=("test:read", "test:write") if write else ("test:read",),
            read_operations=frozenset({"read_op"}),
            write_operations=frozenset({"write_op"}) if write else frozenset(),
            requires_secret=requires_secret,
        )

    def test(self, config, secret):
        if self.fail:
            raise self.fail
        return {"ok": True, "endpoint": config.get("endpoint"), "seen": bool(secret)}

    def execute(self, operation, config, secret, arguments):
        self.calls.append((operation, dict(arguments)))
        if self.fail:
            raise self.fail
        if operation == "write_op" and arguments.get("boom"):
            raise ConnectorError("Recusa controlada do provedor.", error_type="http_error",
                                 status=500)
        return ConnectorResponse({"operation": operation, "arguments": arguments},
                                 usage={"input_tokens": 10, "output_tokens": 5})


class Ambiente:
    def __init__(self, owner="local", **connectors):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = Storage(self.root / "nexus.db", self.root / "events.jsonl")
        self.connectors = connectors or {"fake": FakeConnector()}
        self.center = IntegrationCenter(
            self.storage, self.root, owner=owner,
            connectors=self.connectors, vault=SecretVault(self.root / "secrets",
                                                           environ={"NEXUS_VAULT_KEY": CHAVE}),
        )

    def close(self):
        self.storage.close()
        self.tmp.cleanup()


def configurado(ambiente: Ambiente, provider="fake", *, secret="sk-ficticio-1234567890"):
    return ambiente.center.configure(
        provider, config={"endpoint": "https://example.test/v1"}, secret=secret)


class VaultTests(unittest.TestCase):
    def test_chave_vem_da_variavel_de_ambiente_e_cifra_em_repouso(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = SecretVault(Path(tmp) / "secrets", environ={"NEXUS_VAULT_KEY": CHAVE})
            self.assertEqual(vault.key_source, "environment")
            blob = vault.seal("sk-secreto-ficticio")
            self.assertNotIn("sk-secreto-ficticio", blob)
            self.assertEqual(vault.open(blob), "sk-secreto-ficticio")

    def test_sem_chave_o_cofre_e_gerado_com_permissao_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = SecretVault(Path(tmp) / "secrets", environ={})
            self.assertTrue(vault.available())
            self.assertEqual(vault.key_source, "generated_keyfile")
            mode = (Path(tmp) / "secrets" / "integrations.key").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_arquivo_de_chave_com_permissao_ampla_e_recusado(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "secrets"
            directory.mkdir()
            path = directory / "integrations.key"
            path.write_text(CHAVE, encoding="utf-8")
            os.chmod(path, 0o644)
            vault = SecretVault(directory, environ={})
            self.assertFalse(vault.available())
            with self.assertRaises(VaultUnavailable):
                vault.seal("sk-ficticio")

    def test_credencial_com_espaco_nunca_e_gravada(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = SecretVault(Path(tmp), environ={"NEXUS_VAULT_KEY": CHAVE})
            with self.assertRaises(IntegrationError):
                vault.seal("com espaço")
            with self.assertRaises(IntegrationError):
                vault.seal("")

    def test_segredo_nao_aparece_no_banco_nem_no_log_de_eventos(self):
        ambiente = Ambiente()
        try:
            segredo = "sk-ficticio-NAO-PODE-APARECER-987654"
            configurado(ambiente, secret=segredo)
            for arquivo in ambiente.root.rglob("*"):
                if arquivo.is_file():
                    self.assertNotIn(segredo.encode(), arquivo.read_bytes(), arquivo.name)
            eventos = (ambiente.root / "events.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(segredo, eventos)
            visao = json.dumps(ambiente.center.status("fake"), ensure_ascii=False)
            self.assertNotIn(segredo, visao)
            self.assertIn("••••••••", visao)
        finally:
            ambiente.close()


class StateMachineTests(unittest.TestCase):
    def test_estados_seguem_a_configuracao_real(self):
        ambiente = Ambiente()
        try:
            center = ambiente.center
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.DESCONECTADA.value)
            center.configure("fake", config={"endpoint": "https://example.test/v1"})
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.DESCONECTADA.value)
            center.configure("fake", secret="sk-ficticio-00000000")
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.AGUARDANDO_AUTORIZACAO.value)
            center.authorize("fake")
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.CONECTADA.value)
            center.test("fake")
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.FUNCIONANDO.value)
            self.assertTrue(center.status("fake")["last_check_at"])
            center.revoke("fake", forget=True)
            self.assertEqual(center.status("fake")["state"],
                             IntegrationState.CONFIGURACAO_INCOMPLETA.value)
            self.assertIn("endpoint", center.status("fake")["missing_config"])
        finally:
            ambiente.close()

    def test_teste_com_falha_vai_para_com_erro_e_credencial_invalida_expira(self):
        ambiente = Ambiente(
            erro=FakeConnector("erro", fail=ConnectorError("HTTP 500.", status=500,
                                                           error_type="http_error")),
            expirada=FakeConnector("expirada", fail=ConnectorError(
                "HTTP 401.", status=401, error_type="invalid_credential")),
        )
        try:
            center = ambiente.center
            for provider in ("erro", "expirada"):
                center.configure(provider, config={"endpoint": "https://example.test"},
                                 secret="sk-ficticio-00000000")
                center.authorize(provider)
            with self.assertRaises(IntegrationError) as falha:
                center.test("erro")
            self.assertEqual(falha.exception.kind, "http_error")
            self.assertEqual(center.status("erro")["state"], IntegrationState.COM_ERRO.value)
            with self.assertRaises(IntegrationError) as expirada:
                center.test("expirada")
            self.assertEqual(expirada.exception.kind, "invalid_credential")
            self.assertEqual(center.status("expirada")["state"],
                             IntegrationState.CREDENCIAL_EXPIRADA.value)
            self.assertTrue(center.status("expirada")["last_error"])
        finally:
            ambiente.close()

    def test_configuracao_com_campo_desconhecido_e_recusada(self):
        ambiente = Ambiente()
        try:
            with self.assertRaises(IntegrationError) as ctx:
                ambiente.center.configure("fake", config={"endpoint": "https://x.test",
                                                          "nao_existe": 1})
            self.assertEqual(ctx.exception.kind, "invalid_config")
        finally:
            ambiente.close()


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.ambiente = Ambiente()
        configurado(self.ambiente)
        self.ambiente.center.authorize("fake")
        self.ambiente.center.test("fake")

    def tearDown(self):
        self.ambiente.close()

    def test_leitura_sem_aprovacao_e_escrita_com_aprovacao(self):
        center = self.ambiente.center
        leitura = center.execute("fake", "read_op", {"q": "oi"})
        self.assertFalse(leitura["write"])
        with self.assertRaises(IntegrationError) as ctx:
            center.execute("fake", "write_op", {"value": 1})
        self.assertEqual(ctx.exception.kind, "approval_required")
        escrita = center.execute("fake", "write_op", {"value": 1}, approved=True)
        self.assertTrue(escrita["write"])
        self.assertEqual(escrita["data"]["operation"], "write_op")

    def test_operacao_fora_do_manifesto_e_recusada(self):
        with self.assertRaises(IntegrationError) as ctx:
            self.ambiente.center.execute("fake", "delete_everything", {}, approved=True)
        self.assertEqual(ctx.exception.kind, "unsupported_operation")

    def test_grant_de_projeto_e_agente_isola_o_uso(self):
        center = self.ambiente.center
        center.grant("fake", projects=["projeto-a"], agents=["executor"])
        center.execute("fake", "read_op", {}, project="projeto-a", agent="executor")
        with self.assertRaises(IntegrationError) as ctx:
            center.execute("fake", "read_op", {}, project="projeto-b")
        self.assertEqual(ctx.exception.kind, "grant_denied")
        with self.assertRaises(IntegrationError):
            center.execute("fake", "read_op", {}, project="projeto-a", agent="outro")

    def test_limite_diario_bloqueia_e_aparece_no_erro(self):
        center = self.ambiente.center
        center.configure("fake", config={"endpoint": "https://example.test/v1",
                                         "max_calls_per_day": 1})
        center.authorize("fake")
        center.test("fake")
        center.execute("fake", "read_op", {}, approved=True)
        with self.assertRaises(IntegrationError) as ctx:
            center.execute("fake", "read_op", {}, approved=True)
        self.assertEqual(ctx.exception.kind, "limit_exceeded")
        self.assertEqual(ctx.exception.status, 429)

    def test_revogacao_apaga_a_credencial_e_bloqueia_execucao(self):
        center = self.ambiente.center
        self.assertTrue(center.status("fake")["secret"]["configured"])
        center.revoke("fake")
        depois = center.status("fake")
        self.assertFalse(depois["secret"]["configured"])
        self.assertEqual(depois["state"], IntegrationState.DESCONECTADA.value)
        with self.assertRaises(IntegrationError) as ctx:
            center.execute("fake", "read_op", {})
        self.assertEqual(ctx.exception.kind, "configuration_incomplete")
        center.revoke("fake", forget=True)
        esquecido = center.status("fake")
        self.assertEqual(esquecido["state"], IntegrationState.CONFIGURACAO_INCOMPLETA.value)
        self.assertEqual(esquecido["config"], {})

    def test_uso_e_historico_registram_leitura_escrita_e_falha(self):
        center = self.ambiente.center
        center.execute("fake", "read_op", {})
        center.execute("fake", "write_op", {}, approved=True)
        usage = center.usage("fake")["usage"]
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["reads"], 1)
        self.assertEqual(usage["writes"], 1)
        self.assertEqual(usage["failures"], 0)
        eventos = {item["event"] for item in center.history("fake")}
        self.assertIn("integration_executed", eventos)
        self.assertIn("integration_tested", eventos)


class IsolationTests(unittest.TestCase):
    def test_credenciais_nao_cruzam_entre_donos(self):
        dono_a = Ambiente(owner="alice")
        dono_b = Ambiente(owner="bob")
        try:
            configurado(dono_a)
            dono_a.center.authorize("fake")
            dono_a.center.test("fake")
            self.assertEqual(dono_a.center.status("fake")["state"],
                             IntegrationState.FUNCIONANDO.value)
            visao_b = dono_b.center.status("fake")
            self.assertEqual(visao_b["state"], IntegrationState.DESCONECTADA.value)
            self.assertFalse(visao_b["secret"]["configured"])
            with self.assertRaises(IntegrationError):
                dono_b.center.execute("fake", "read_op", {})
            self.assertEqual(dono_b.center.catalog()[0]["owner"], "bob")
            self.assertEqual(dono_a.center._entity_id("fake"),
                             dono_a.center._entity_id("fake"))
            self.assertNotEqual(dono_a.center._entity_id("fake"),
                                dono_b.center._entity_id("fake"))
        finally:
            dono_a.close()
            dono_b.close()


class OrchestratorTests(unittest.TestCase):
    def test_selecao_automatica_mostra_pronto_e_bloqueado_com_motivo_real(self):
        ambiente = Ambiente()
        try:
            center = ambiente.center
            planner = IntegrationOrchestrator(center)
            plano = planner.plan("Resuma meu texto e salve um documento")
            self.assertTrue(plano["automatic_selection"])
            self.assertGreaterEqual(plano["blocked"], 1)
            motivos = [step["reason"] for step in plano["steps"] if step["status"] == "blocked"]
            self.assertTrue(any("falta configurar" in (motivo or "") for motivo in motivos),
                            motivos)
            for step in plano["steps"]:
                if step["status"] == "blocked":
                    self.assertIsNone(step["integration"])

            configurado(ambiente)
            center.authorize("fake")
            center.test("fake")
            plano = planner.plan("Resuma meu texto")
            self.assertIn("fake", plano["integrations_ready"])
            self.assertTrue(all(step["status"] == "ready" for step in plano["steps"]
                                if step["capability"] == "text"))
        finally:
            ambiente.close()

    def test_selecao_respeita_grant_do_projeto(self):
        ambiente = Ambiente()
        try:
            configurado(ambiente)
            ambiente.center.authorize("fake")
            ambiente.center.test("fake")
            ambiente.center.grant("fake", projects=["so-este"])
            planner = IntegrationOrchestrator(ambiente.center)
            self.assertEqual(ambiente.center.select("text", project="outro"), None)
            self.assertEqual(ambiente.center.select("text", project="so-este"), "fake")
            plano = planner.plan("Resuma isto", project="outro")
            self.assertEqual(plano["integrations_ready"], [])
        finally:
            ambiente.close()


class ReadinessTests(unittest.TestCase):
    def test_ready_lista_somente_integracoes_usaveis(self):
        ambiente = Ambiente()
        try:
            center = ambiente.center
            self.assertEqual(center.ready(), [])
            configurado(ambiente)
            center.authorize("fake")
            self.assertEqual(center.ready(), ["fake"])
            center.test("fake")
            self.assertEqual(center.ready(), ["fake"])
        finally:
            ambiente.close()


if __name__ == "__main__":
    unittest.main()
