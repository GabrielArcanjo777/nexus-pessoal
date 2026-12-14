"""B3 — `restore` pela CLI, com aprovação humana explícita (`approve`/`reject`).

Workspace temporário e dados fictícios. Nenhum teste toca o banco histórico.
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent.cli import main
from agent.memory import MemoryService
from agent.storage import Storage


def _rodar(*argv: str) -> tuple[int, dict]:
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida):
        codigo = main(list(argv))
    texto = saida.getvalue()
    return codigo, (json.loads(texto) if texto.strip() else {})


class CliRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.data = self.workspace / ".ai-agent"
        storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        try:
            memory = MemoryService(storage, vault=None)
            memory.state.create("fact", "Antes do backup", body="conteúdo fictício original")
            self.prepared = memory.state.create("prepared_context", "Contexto preparado fictício",
                                                status="prepared").id
            backup = memory.backup(self.root / "backups", include_vault=False, label="teste-cli")
            self.backup_path = backup["path"]
            self.entidades_backup = backup["entities"]
            memory.state.create("fact", "Depois do backup", body="não deve sobreviver ao restore")
        finally:
            storage.close()

    def tearDown(self):
        self.tmp.cleanup()

    # ------------------------------------------------------------ utilitários
    def _abrir(self) -> Storage:
        return Storage(self.data / "agent.db", self.data / "events.jsonl")

    def _titulos(self) -> list[str]:
        storage = self._abrir()
        try:
            return [e.title for e in storage.list()]
        finally:
            storage.close()

    def _aprovacoes(self) -> list:
        storage = self._abrir()
        try:
            return storage.list("approval")
        finally:
            storage.close()

    def _restore(self, path: str | None = None) -> tuple[int, dict]:
        return _rodar("restore", "--workspace", str(self.workspace), "--path", path or self.backup_path)

    # ------------------------------------------------------------ casos
    def test_restore_sem_aprovacao_nao_restaura_e_cria_pedido_pendente(self):
        codigo, saida = self._restore()
        self.assertEqual(codigo, 2, saida)
        self.assertFalse(saida["restaurado"])
        aprovacao_id = saida["aprovacao"]["id"]
        self.assertTrue(aprovacao_id.startswith("APR-"), saida)
        self.assertEqual(saida["aprovacao"]["status"], "pending")
        self.assertIn(f"approve --workspace", saida["acao"])
        self.assertIn(f"--id {aprovacao_id}", saida["acao"])

        # Banco intacto: o dado posterior ao backup continua lá.
        self.assertIn("Depois do backup", self._titulos())
        pendentes = [a for a in self._aprovacoes() if a.status == "pending"]
        self.assertEqual([a.id for a in pendentes], [aprovacao_id])
        self.assertEqual(pendentes[0].metadata["action"], "restore_backup")

        # Repetir sem aprovar não duplica o pedido.
        codigo, outra = self._restore()
        self.assertEqual(codigo, 2)
        self.assertEqual(outra["aprovacao"]["id"], aprovacao_id)
        self.assertEqual(len([a for a in self._aprovacoes() if a.status == "pending"]), 1)

    def test_approve_e_restore_volta_ao_estado_do_backup(self):
        _, pedido = self._restore()
        aprovacao_id = pedido["aprovacao"]["id"]

        codigo, decisao = _rodar("approve", "--workspace", str(self.workspace),
                                 "--id", aprovacao_id, "--body", "conferi o backup de teste")
        self.assertEqual(codigo, 0, decisao)
        self.assertEqual(decisao["status"], "approved")
        self.assertEqual(decisao["action"], "restore_backup")

        codigo, resultado = self._restore()
        self.assertEqual(codigo, 0, resultado)
        for chave in ("restored_from", "safety_backup", "entities",
                      "prepared_contexts_expired", "conversations_released"):
            self.assertIn(chave, resultado)
        self.assertEqual(resultado["entities"], self.entidades_backup)
        self.assertIn(self.prepared, resultado["prepared_contexts_expired"])
        self.assertEqual(resultado["conversations_released"], [])

        seguranca = Path(resultado["safety_backup"])
        self.assertTrue(seguranca.exists())
        self.assertTrue(seguranca.is_relative_to(self.data / "backups"))
        verificacao = MemoryService.verify_backup(seguranca)
        self.assertTrue(verificacao["ok"], verificacao)

        titulos = self._titulos()
        self.assertNotIn("Depois do backup", titulos)
        self.assertIn("Antes do backup", titulos)
        storage = self._abrir()
        try:
            self.assertEqual(storage.get(self.prepared).status, "expired")
        finally:
            storage.close()

        # A aprovação foi consumida (no estado anterior, guardado no backup de segurança)
        # e não vive no banco restaurado: um novo restore pede aprovação de novo.
        codigo, de_novo = self._restore()
        self.assertEqual(codigo, 2, de_novo)
        self.assertEqual(de_novo["aprovacao"]["status"], "pending")
        self.assertNotIn("Depois do backup", self._titulos())

    def test_reject_mantem_banco_e_restore_continua_bloqueado(self):
        _, pedido = self._restore()
        aprovacao_id = pedido["aprovacao"]["id"]
        codigo, decisao = _rodar("reject", "--workspace", str(self.workspace),
                                 "--id", aprovacao_id, "--body", "não é este backup")
        self.assertEqual(codigo, 0, decisao)
        self.assertEqual(decisao["status"], "rejected")

        codigo, saida = self._restore()
        self.assertEqual(codigo, 2, saida)
        self.assertNotEqual(saida["aprovacao"]["id"], aprovacao_id)
        self.assertIn("Depois do backup", self._titulos())

    def test_backup_inexistente_ou_sem_manifest_bloqueia_sem_alterar(self):
        vazio = self.root / "nao-e-backup"
        vazio.mkdir()
        antes = self._titulos()
        for caminho in (vazio, self.root / "nao-existe"):
            codigo, saida = self._restore(str(caminho))
            self.assertEqual(codigo, 2, saida)
            self.assertEqual(saida["erro"], "BackupInvalido")
            self.assertFalse(saida["restaurado"])
        self.assertEqual(self._titulos(), antes)
        self.assertEqual(self._aprovacoes(), [])
        self.assertFalse((vazio / "agent.db").exists(), "verificar não pode criar arquivo no backup")

    def test_backup_corrompido_bloqueia_sem_alterar(self):
        (Path(self.backup_path) / "events.jsonl").write_text("adulterado\n", encoding="utf-8")
        codigo, saida = self._restore()
        self.assertEqual(codigo, 2, saida)
        self.assertEqual(saida["erro"], "BackupInvalido")
        self.assertIn("events.jsonl", saida["verificacao"]["hash_mismatch"])
        self.assertIn("Depois do backup", self._titulos())
        self.assertEqual(self._aprovacoes(), [])

    def test_restore_exige_path_e_workspace(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as erro:
                main(["restore", "--workspace", str(self.workspace)])
            self.assertEqual(erro.exception.code, 2)
            with self.assertRaises(SystemExit) as erro:
                main(["restore", "--path", self.backup_path])
            self.assertEqual(erro.exception.code, 2)

    def test_approve_exige_id_e_motivo(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as erro:
                main(["approve", "--workspace", str(self.workspace), "--id", "APR-001"])
            self.assertEqual(erro.exception.code, 2)
            with self.assertRaises(SystemExit) as erro:
                main(["approve", "--workspace", str(self.workspace), "--body", "motivo"])
            self.assertEqual(erro.exception.code, 2)

    def test_approve_de_id_inexistente_ou_ja_decidido_retorna_2(self):
        codigo, saida = _rodar("approve", "--workspace", str(self.workspace),
                               "--id", "APR-999", "--body", "motivo")
        self.assertEqual(codigo, 2, saida)
        _, pedido = self._restore()
        aprovacao_id = pedido["aprovacao"]["id"]
        self.assertEqual(_rodar("approve", "--workspace", str(self.workspace),
                                "--id", aprovacao_id, "--body", "ok")[0], 0)
        codigo, saida = _rodar("reject", "--workspace", str(self.workspace),
                               "--id", aprovacao_id, "--body", "mudei de ideia")
        self.assertEqual(codigo, 2, saida)


if __name__ == "__main__":
    unittest.main()
