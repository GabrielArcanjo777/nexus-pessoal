"""B4 e B5 do plano de execução.

B4 (G-3): o `mcp-serve` resolvia workspace e vault por regra própria — workspace
caía para `CONTEXTFORGE_WORKSPACE` ou para a pasta do pacote, vault vinha de
`CONTEXTFORGE_VAULT` — e abria o banco com migração automática. O painel já
exige `--workspace` explícito e recebe vault só por `--vault`. Estes testes fixam
a mesma regra para o servidor MCP.

B5: dois backups com o mesmo rótulo no mesmo segundo colidiam no `mkdir`.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from agent import mcp_server
from agent.governance import Redactor
from agent.memory import PACKAGE_ROOT, MemoryService, load_config
from agent.state import StateEngine
from agent.storage import MigracaoPendente, Storage


def _mensagens(*mensagens: dict) -> io.StringIO:
    return io.StringIO("".join(json.dumps(m) + "\n" for m in mensagens))


INICIO = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "teste"}}}
LISTAR = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cf_list_projects", "arguments": {}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.raiz = Path(self.tmp.name)
        self.workspace = self.raiz / "ws"
        self.workspace.mkdir()
        # Nenhum teste herda o ambiente real: ADR-007 manda CONTEXTFORGE_VAULT desdefinida.
        limpo = {k: v for k, v in os.environ.items() if k not in {"CONTEXTFORGE_VAULT", "CONTEXTFORGE_WORKSPACE"}}
        self.ambiente = mock.patch.dict(os.environ, limpo, clear=True)
        self.ambiente.start()

    def tearDown(self):
        self.ambiente.stop()
        self.tmp.cleanup()


class McpWorkspaceTests(Base):
    def test_sem_workspace_explicito_recusa_sem_criar_banco(self):
        corrente = self.raiz / "corrente"
        por_ambiente = self.raiz / "por-ambiente"
        corrente.mkdir()
        por_ambiente.mkdir()
        pacote_tinha_banco = (PACKAGE_ROOT / ".ai-agent").exists()
        saida = io.StringIO()
        anterior = Path.cwd()
        os.chdir(corrente)
        try:
            with mock.patch.dict(os.environ, {"CONTEXTFORGE_WORKSPACE": str(por_ambiente)}):
                with self.assertRaises(ValueError) as recusa:
                    mcp_server.serve(None, stdin=_mensagens(INICIO), stdout=saida)
        finally:
            os.chdir(anterior)
        self.assertIn("--workspace", str(recusa.exception))
        self.assertEqual(saida.getvalue(), "", "nada pode ir ao canal JSON-RPC antes de abrir o banco")
        self.assertFalse((corrente / ".ai-agent").exists(), "não pode criar banco no diretório corrente")
        self.assertFalse((por_ambiente / ".ai-agent").exists(), "CONTEXTFORGE_WORKSPACE não pode escolher o banco")
        self.assertEqual((PACKAGE_ROOT / ".ai-agent").exists(), pacote_tinha_banco,
                         "não pode criar banco na pasta do pacote")

    def test_workspace_inexistente_recusa_sem_criar(self):
        inexistente = self.raiz / "nao-existe"
        with self.assertRaises(ValueError):
            mcp_server.serve(inexistente, stdin=_mensagens(INICIO), stdout=io.StringIO())
        self.assertFalse(inexistente.exists())

    def test_com_workspace_abre_o_banco_desse_workspace(self):
        saida = io.StringIO()
        mcp_server.serve(self.workspace, stdin=_mensagens(INICIO, LISTAR), stdout=saida)
        respostas = [json.loads(linha) for linha in saida.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in respostas], [1, 2])
        self.assertFalse(respostas[1]["result"]["isError"])
        eventos = (self.workspace / ".ai-agent" / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn("mcp_tool_called", eventos)

    def test_banco_com_dados_e_migracao_pendente_nao_e_migrado(self):
        dados = self.workspace / ".ai-agent"
        storage = Storage(dados / "agent.db", dados / "events.jsonl")
        StateEngine(storage).create("fact", "Dado legado", "não pode ser migrado sem backup")
        storage.connection.execute("PRAGMA user_version=0")
        storage.connection.commit()
        storage.close()
        saida = io.StringIO()
        with self.assertRaises(MigracaoPendente):
            mcp_server.serve(self.workspace, stdin=_mensagens(INICIO), stdout=saida)
        self.assertEqual(saida.getvalue(), "")
        conexao = sqlite3.connect(dados / "agent.db")
        try:
            self.assertEqual(conexao.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            conexao.close()


class McpVaultTests(Base):
    def _config_com_vault(self, valor: str) -> None:
        (self.workspace / "contextforge.json").write_text(json.dumps({"vault": valor}), encoding="utf-8")

    def test_vault_do_argumento_vence_o_do_contextforge_json(self):
        self._config_com_vault(str(self.raiz / "vault-arquivo"))
        config = load_config(self.workspace, vault=self.raiz / "vault-argumento")
        self.assertEqual(Path(config["vault"]), (self.raiz / "vault-argumento").resolve())
        self.assertEqual(config["vault_source"], "--vault")

    def test_vault_do_contextforge_json_quando_nao_ha_argumento(self):
        self._config_com_vault(str(self.raiz / "vault-arquivo"))
        config = load_config(self.workspace)
        self.assertEqual(Path(config["vault"]), (self.raiz / "vault-arquivo").resolve())
        self.assertEqual(config["vault_source"], "contextforge.json")

    def test_vault_relativo_no_contextforge_json_e_relativo_ao_workspace(self):
        self._config_com_vault("meu-vault")
        config = load_config(self.workspace)
        self.assertEqual(Path(config["vault"]), (self.workspace / "meu-vault").resolve())

    def test_contextforge_vault_do_ambiente_e_ignorado(self):
        with mock.patch.dict(os.environ, {"CONTEXTFORGE_VAULT": str(self.raiz / "vault-ambiente")}):
            config = load_config(self.workspace)
        self.assertIsNone(config.get("vault"))
        self.assertIsNone(config["vault_source"])

    def test_serve_entrega_o_vault_resolvido_ao_servico(self):
        vault = self.raiz / "vault-argumento"
        with mock.patch.object(mcp_server, "MemoryService", wraps=MemoryService) as servico:
            mcp_server.serve(self.workspace, stdin=_mensagens(INICIO), stdout=io.StringIO(), vault=vault)
        self.assertEqual(Path(servico.call_args.args[1]), vault.resolve())


class _Congelado(datetime):
    """Relógio parado: todos os backups caem no mesmo segundo."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 29, 10, 20, 30, tzinfo=tz)


class BackupMesmoSegundoTests(Base):
    def setUp(self):
        super().setUp()
        dados = self.workspace / ".ai-agent"
        self.storage = Storage(dados / "agent.db", dados / "events.jsonl")
        self.memory = MemoryService(self.storage)
        self.memory.state.create("fact", "Antes do backup", body="conteúdo")

    def tearDown(self):
        self.storage.close()
        super().tearDown()

    def test_backups_com_mesmo_rotulo_no_mesmo_segundo_nao_colidem(self):
        destino = self.raiz / "backups"
        with mock.patch("agent.memory.datetime", _Congelado):
            caminhos = [self.memory.backup(destino, include_vault=False, label="teste")["path"] for _ in range(3)]
        self.assertEqual(len(set(caminhos)), 3, caminhos)
        nomes = [Path(c).name for c in caminhos]
        self.assertEqual(nomes, ["2026-11-29_10-20-30-teste", "2026-11-29_10-20-30-teste-2",
                                 "2026-11-29_10-20-30-teste-3"])
        for caminho in caminhos:
            self.assertTrue(MemoryService.verify_backup(caminho)["ok"], caminho)
            self.assertEqual(Redactor().redact(caminho), caminho, "nome do backup não pode ser mascarado")


if __name__ == "__main__":
    unittest.main()
