"""Aprovação cujo alvo o Redactor mascara por engano.

Falha intermitente achada em 29/11/2026: o carimbo do backup (`AAAAMMDD-HHMMSS`,
14 dígitos) passa no teste de Luhn em cerca de 1 a cada 10 horários e era gravado
como `[CARTAO]` no alvo da aprovação. A comparação com o caminho real nunca batia
e o restore pedia aprovação de novo, sem fim.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from agent.governance import Redactor
from agent.memory import ApprovalRequired, MemoryService
from agent.storage import Storage


def _carimbos_mascarados(quantidade: int) -> list[str]:
    """Carimbos no formato antigo que o Redactor mascara."""
    r, achados = Redactor(), []
    momento = datetime(2026, 11, 29, 0, 0, 0)
    while len(achados) < quantidade:
        carimbo = momento.strftime("%Y%m%d-%H%M%S")
        if "[CARTAO]" in r.redact(f"backups/{carimbo}-x"):
            achados.append(carimbo)
        momento += timedelta(seconds=1)
    return achados


class AlvoMascaradoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        data = Path(self.tmp.name) / ".ai-agent"
        self.storage = Storage(data / "agent.db", data / "events.jsonl")
        self.memory = MemoryService(self.storage)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def _aprovar(self, alvo: str):
        with self.assertRaises(ApprovalRequired) as pedido:
            self.memory.require_approval("restore_backup", alvo, "human-cli", "teste")
        self.memory.decide_approval(pedido.exception.approval.id, True, "humano", human=True)

    def test_aprovacao_vale_para_o_alvo_real_mesmo_mascarado_no_registro(self):
        alvo = f"C:/dados/backups/{_carimbos_mascarados(1)[0]}-label"
        self._aprovar(alvo)
        aprovada = self.memory.require_approval("restore_backup", alvo, "human-cli", "teste")
        self.assertEqual(aprovada.status, "approved")

    def test_aprovacao_nao_vale_para_outro_alvo_com_a_mesma_mascara(self):
        primeiro, segundo = _carimbos_mascarados(2)
        alvo_a = f"C:/dados/backups/{primeiro}-label"
        alvo_b = f"C:/dados/backups/{segundo}-label"
        self.assertEqual(Redactor().redact(alvo_a), Redactor().redact(alvo_b))
        self._aprovar(alvo_a)
        with self.assertRaises(ApprovalRequired):
            self.memory.require_approval("restore_backup", alvo_b, "human-cli", "teste")

    def test_pedido_repetido_para_alvo_mascarado_nao_duplica(self):
        alvo = f"C:/dados/backups/{_carimbos_mascarados(1)[0]}-label"
        primeiro = self.memory.request_approval(None, "restore_backup", alvo, "x", "human-cli")
        segundo = self.memory.request_approval(None, "restore_backup", alvo, "x", "human-cli")
        self.assertEqual(primeiro["id"], segundo["id"])
        self.assertTrue(segundo["duplicate"])

    def test_nome_de_backup_novo_nao_e_mascarado(self):
        backup = self.memory.backup(Path(self.tmp.name) / "backups", include_vault=False, label="teste")
        self.assertEqual(Redactor().redact(backup["path"]), backup["path"])


if __name__ == "__main__":
    unittest.main()
