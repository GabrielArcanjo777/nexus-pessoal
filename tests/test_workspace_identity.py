"""Identidade do workspace, servidor único, trava de migração e envio interrompido.

Achados de 29/11/2026 que estes testes fixam:

- O dashboard que atendia o workspace histórico rodou sem vault; o CLI usa o
  diretório corrente quando falta `--workspace` e cria banco vazio sem avisar,
  e foi assim que surgiu um segundo banco, vazio, no checkout de código.
- `http.server` liga `SO_REUSEADDR`; no Windows isso pode deixar dois
  servidores na mesma porta.
- `Storage()` aplica migrações ao abrir; um banco real seria migrado pelo
  primeiro processo que o abrisse.
- Se o processo morre no meio de um envio, a conversa fica travada em
  `sending` e não havia saída humana.

Tudo em diretórios temporários.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import socket
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from agent.adapters import MockProvider
from agent.cli import main
from agent.context_core import ContextPort
from agent.gateway import Gateway, ProviderRegistry
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n## Contexto\nProjeto temporário de identidade.\n\n"
    "## Responsabilidades\nExecutor.\n### Limites\n- Não publicar.\n\n"
    "## Requisitos\n- Diagnóstico somente leitura.\n### Critérios de aceite\n- [ ] Nada muda.\n\n"
    "## Supervisão humana (HITL)\n- Aprovar publicação.\n"
)


def _cli(*args) -> tuple[int, str]:
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(io.StringIO()):
        try:
            codigo = main(list(args))
        except SystemExit as fim:
            codigo = fim.code if isinstance(fim.code, int) else 2
    return codigo, saida.getvalue()


def _digest(pasta: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(pasta.iterdir()) if p.is_file()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        pasta = self.vault / "02 - Projetos" / "Exemplo"
        pasta.mkdir(parents=True)
        (pasta / "AOP.md").write_text(CONTRATO, encoding="utf-8")
        self.workspace = self.root / "ws"
        self.data = self.workspace / ".ai-agent"

    def tearDown(self):
        self.tmp.cleanup()

    def sincronizar(self):
        core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.vault)
        core.sync()
        core.close()


class DoctorTests(Base):
    def test_workspace_saudavel_com_vault_certo(self):
        self.sincronizar()
        antes = _digest(self.data)
        codigo, texto = _cli("doctor", "--workspace", str(self.workspace), "--vault", str(self.vault))
        laudo = json.loads(texto)
        self.assertEqual(codigo, 0, laudo)
        self.assertEqual(laudo["blockers"], [])
        self.assertEqual(laudo["database"]["quick_check"], "ok")
        self.assertGreater(laudo["database"]["entities"], 0)
        self.assertEqual(laudo["database"]["pending_migrations"], [])
        self.assertEqual(laudo["vault"]["sources_missing"], 0)
        self.assertGreater(laudo["vault"]["content_match"], 0)
        self.assertEqual(laudo["vault"]["content_diverge"], 0)
        self.assertEqual(laudo["events"]["db_ids_missing_from_log"], [])
        # Somente leitura: nenhum byte dos arquivos do workspace mudou.
        self.assertEqual(_digest(self.data), antes)

    def test_workspace_sem_banco_bloqueia_e_nao_cria_nada(self):
        self.workspace.mkdir()
        codigo, texto = _cli("doctor", "--workspace", str(self.workspace))
        laudo = json.loads(texto)
        self.assertEqual(codigo, 2)
        self.assertTrue(any("banco" in b for b in laudo["blockers"]), laudo["blockers"])
        self.assertFalse(self.data.exists(), "o diagnóstico não pode criar o banco")

    def test_vault_errado_aparece_como_divergencia(self):
        self.sincronizar()
        outro = self.root / "outro-vault"
        (outro / "02 - Projetos").mkdir(parents=True)
        _, texto = _cli("doctor", "--workspace", str(self.workspace), "--vault", str(outro))
        laudo = json.loads(texto)
        self.assertGreater(laudo["vault"]["sources_missing"], 0)
        self.assertTrue(any("vault" in w for w in laudo["warnings"]), laudo["warnings"])

    def test_sem_vault_e_sem_workspace_explicito_gera_avisos(self):
        self.sincronizar()
        with patch("agent.cli.Path.cwd", return_value=self.workspace):
            _, texto = _cli("doctor")
        laudo = json.loads(texto)
        self.assertEqual(laudo["workspace"]["source"], "diretorio_atual")
        avisos = " ".join(laudo["warnings"])
        self.assertIn("diretório atual", avisos)
        self.assertIn("vault", avisos)

    def test_dados_dentro_de_checkout_git_geram_aviso(self):
        self.sincronizar()
        (self.workspace / ".git").mkdir()
        _, texto = _cli("doctor", "--workspace", str(self.workspace), "--vault", str(self.vault))
        laudo = json.loads(texto)
        self.assertTrue(laudo["workspace"]["inside_git_checkout"])
        self.assertTrue(any("checkout" in w for w in laudo["warnings"]))

    def test_porta_ocupada_indica_servidor_ja_ativo(self):
        self.sincronizar()
        ouvinte = socket.socket()
        ouvinte.bind(("127.0.0.1", 0))
        ouvinte.listen(1)
        try:
            porta = ouvinte.getsockname()[1]
            _, texto = _cli("doctor", "--workspace", str(self.workspace), "--vault", str(self.vault),
                            "--port", str(porta))
        finally:
            ouvinte.close()
        laudo = json.loads(texto)
        self.assertTrue(laudo["port"]["in_use"])
        self.assertTrue(any("porta" in w for w in laudo["warnings"]))


class SaidaUtf8Tests(Base):
    def test_cli_em_pipe_emite_utf8(self):
        import os
        import subprocess
        import sys
        pasta = self.root / "Projeção ação"
        pasta.mkdir()
        raiz = Path(__file__).resolve().parent.parent
        ambiente = {k: v for k, v in os.environ.items() if k not in {"CONTEXTFORGE_VAULT", "PYTHONIOENCODING", "PYTHONUTF8"}}
        processo = subprocess.run([sys.executable, "-m", "agent", "doctor", "--workspace", str(pasta)],
                                  cwd=raiz, capture_output=True, env=ambiente, timeout=120)
        laudo = json.loads(processo.stdout.decode("utf-8"))
        self.assertIn("Projeção ação", laudo["workspace"]["path"])
        self.assertEqual(processo.returncode, 2)


class ServeGuardTests(Base):
    def test_serve_sem_workspace_explicito_e_recusado(self):
        with patch("agent.dashboard.serve") as servir, patch("agent.cli.Path.cwd", return_value=self.workspace):
            codigo, _ = _cli("serve", "--port", "8767")
        self.assertNotEqual(codigo, 0)
        servir.assert_not_called()
        self.assertFalse(self.data.exists(), "recusar não pode deixar banco criado")

    def test_porta_ocupada_vira_erro_claro(self):
        self.sincronizar()
        ouvinte = socket.socket()
        ouvinte.bind(("127.0.0.1", 0))
        ouvinte.listen(1)
        try:
            porta = ouvinte.getsockname()[1]
            codigo, texto = _cli("serve", "--workspace", str(self.workspace), "--vault", str(self.vault),
                                 "--port", str(porta))
        finally:
            ouvinte.close()
        self.assertEqual(codigo, 4)
        self.assertIn("já está em uso", json.loads(texto)["mensagem"])

    def test_servidor_do_painel_nao_compartilha_porta(self):
        from agent.dashboard import ExclusiveHTTPServer
        from http.server import BaseHTTPRequestHandler
        ouvinte = socket.socket()
        ouvinte.bind(("127.0.0.1", 0))
        ouvinte.listen(1)
        try:
            with self.assertRaises(OSError):
                ExclusiveHTTPServer(("127.0.0.1", ouvinte.getsockname()[1]), BaseHTTPRequestHandler)
        finally:
            ouvinte.close()


class MigrationGateTests(Base):
    def _banco_legado(self):
        """Banco v0 com dado, como os anteriores à Fase 2."""
        storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        from agent.state import StateEngine
        StateEngine(storage).create("fact", "Dado legado", "não pode ser migrado sem backup")
        storage.connection.execute("PRAGMA user_version=0")
        storage.connection.commit()
        storage.close()

    def test_banco_com_dados_e_migracao_pendente_nao_e_migrado_ao_abrir(self):
        self._banco_legado()
        codigo, texto = _cli("integrity", "--workspace", str(self.workspace))
        self.assertEqual(codigo, 5)
        erro = json.loads(texto)
        self.assertEqual(erro["erro"], "MigracaoPendente")
        self.assertEqual(erro["pendentes"], [1])
        versao = sqlite3.connect(self.data / "agent.db").execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(versao, 0)

    def test_migrate_faz_backup_verificado_e_depois_migra(self):
        self._banco_legado()
        codigo, texto = _cli("migrate", "--workspace", str(self.workspace))
        self.assertEqual(codigo, 0, texto)
        resultado = json.loads(texto)
        self.assertEqual(resultado["aplicadas"], ["declarar_schema_auditado"])
        self.assertTrue(resultado["backup"]["ok"])
        self.assertTrue(Path(resultado["backup"]["path"]).exists())
        codigo, _ = _cli("integrity", "--workspace", str(self.workspace))
        self.assertEqual(codigo, 0)

    def test_banco_novo_sem_dados_continua_sendo_criado_ja_migrado(self):
        storage = Storage(self.data / "agent.db", self.data / "events.jsonl", apply_migrations=False)
        try:
            self.assertEqual(storage.connection.execute("PRAGMA user_version").fetchone()[0], 1)
        finally:
            storage.close()


class EnvioInterrompidoTests(Base):
    def setUp(self):
        super().setUp()
        self.sincronizar()
        self.core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.vault)
        registry = ProviderRegistry()
        registry.register(MockProvider(reply="ok"))
        self.gateway = Gateway(self.core, registry)
        conversa = self.gateway.start_conversation("exemplo", "Tarefa interrompida")
        self.conversa = conversa["id"]
        # Simula o processo morrendo no meio do envio: trava tomada, execução em curso, sem liberação.
        travada = self.gateway._lock_conversation(self.conversa)
        self.turno, self.execucao = self.gateway._open_turn(
            travada, "mock", "pergunta", "prompt", 1, False, None, "executor", "nexus", status_execucao="running")

    def tearDown(self):
        self.core.close()
        super().tearDown()

    def test_conversa_travada_recusa_novo_envio(self):
        with self.assertRaisesRegex(ValueError, "envio em andamento"):
            self.gateway.send_turn(self.conversa, "mock", "outra pergunta")

    def test_liberacao_exige_humano(self):
        with self.assertRaises(PermissionError):
            self.gateway.release_interrupted_conversation(self.conversa, "verifiquei", human=False)

    def test_liberacao_recente_e_recusada(self):
        with self.assertRaisesRegex(ValueError, "minutos"):
            self.gateway.release_interrupted_conversation(self.conversa, "verifiquei", human=True)

    def test_liberacao_marca_resultado_incerto_e_reabre(self):
        resultado = self.gateway.release_interrupted_conversation(
            self.conversa, "conferi o painel do provedor", human=True, min_age=timedelta(0))
        self.assertEqual(resultado["executions_marked_incomplete"], [self.execucao.id])
        self.assertEqual(self.gateway.conversation(self.conversa)["status"], "open")
        execucao = self.gateway.executions(self.turno.id)[0]
        self.assertEqual(execucao["status"], "incomplete")
        self.assertFalse(execucao["safe_to_retry"])
        self.assertIn("interrompido", execucao["error"])
        self.assertEqual(self.gateway.conversation(self.conversa)["turns"][0]["status"], "failed")
        eventos = [e["event"] for e in self.core.storage.events()]
        self.assertIn("conversation_released_by_human", eventos)
        # Depois de liberada, a conversa aceita novo envio.
        self.assertEqual(self.gateway.send_turn(self.conversa, "mock", "retomada")["index"], 2)

    def test_conversa_aberta_nao_precisa_de_liberacao(self):
        self.gateway.release_interrupted_conversation(self.conversa, "x", human=True, min_age=timedelta(0))
        with self.assertRaisesRegex(ValueError, "não está travada"):
            self.gateway.release_interrupted_conversation(self.conversa, "x", human=True, min_age=timedelta(0))

    def test_cli_libera_com_motivo(self):
        self.core.close()
        codigo, texto = _cli("release-conversation", "--workspace", str(self.workspace), "--id", self.conversa,
                             "--body", "conferi o provedor", "--min-age-minutes", "0")
        self.core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.vault)
        self.assertEqual(codigo, 0, texto)
        self.assertEqual(json.loads(texto)["conversation"], self.conversa)
        codigo, _ = _cli("release-conversation", "--workspace", str(self.workspace), "--id", self.conversa)
        self.assertNotEqual(codigo, 0, "sem motivo, a liberação é recusada")

    def test_doctor_aponta_conversa_travada(self):
        _, texto = _cli("doctor", "--workspace", str(self.workspace), "--vault", str(self.vault))
        laudo = json.loads(texto)
        self.assertIn(self.conversa, laudo["database"]["stuck_conversations"])
        self.assertTrue(any("release-conversation" in w for w in laudo["warnings"]))


if __name__ == "__main__":
    unittest.main()
