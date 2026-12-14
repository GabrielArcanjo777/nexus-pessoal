"""Comandos de credencial no CLI (B9): a chave nunca passa por argumento nem aparece na saída.

Só valores fictícios, só diretório temporário. A chave entra por `getpass`
(simulado aqui) e apenas num terminal interativo.
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.cli import main

FICTICIA = "sk-teste-ficticio-cli-789"


def _cli(*args, tty=True, senhas=(), respostas=()):
    saida, erro = io.StringIO(), io.StringIO()
    with patch("sys.stdin") as entrada, patch("getpass.getpass", side_effect=list(senhas)), \
            patch("builtins.input", side_effect=list(respostas)), \
            contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erro):
        entrada.isatty.return_value = tty
        try:
            codigo = main(list(args))
        except SystemExit as fim:
            codigo = fim.code if isinstance(fim.code, int) else 2
    return codigo, saida.getvalue() + erro.getvalue()


@unittest.skipUnless(sys.platform == "win32", "armazenamento protegido usa a DPAPI do Windows")
class CredenciaisCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.ws = str(Path(self.tmp.name) / "ws")
        Path(self.ws).mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_status_delete_sem_expor_o_valor(self):
        codigo, texto = _cli("credentials-set", "--workspace", self.ws, "--provider", "anthropic",
                             senhas=[FICTICIA, FICTICIA])
        self.assertEqual(codigo, 0, texto)
        self.assertNotIn(FICTICIA, texto)
        codigo, texto = _cli("credentials-status", "--workspace", self.ws)
        self.assertEqual(codigo, 0)
        estado = json.loads(texto)["credenciais"]
        self.assertEqual(estado, {"anthropic": "configurada", "openai": "ausente"})
        self.assertNotIn(FICTICIA, texto)
        codigo, texto = _cli("credentials-delete", "--workspace", self.ws, "--provider", "anthropic", respostas=["s"])
        self.assertEqual(codigo, 0, texto)
        self.assertEqual(json.loads(_cli("credentials-status", "--workspace", self.ws)[1])["credenciais"]["anthropic"],
                         "ausente")
        for arquivo in Path(self.ws).rglob("*"):
            if arquivo.is_file():
                self.assertNotIn(FICTICIA.encode(), arquivo.read_bytes())

    def test_set_recusa_sem_terminal_interativo(self):
        codigo, texto = _cli("credentials-set", "--workspace", self.ws, "--provider", "openai", tty=False)
        self.assertEqual(codigo, 2)
        self.assertIn("terminal interativo", texto)
        self.assertFalse((Path(self.ws) / ".ai-agent" / "credentials").exists())

    def test_set_recusa_quando_as_duas_digitacoes_divergem(self):
        codigo, texto = _cli("credentials-set", "--workspace", self.ws, "--provider", "openai",
                             senhas=[FICTICIA, FICTICIA + "x"])
        self.assertEqual(codigo, 2)
        self.assertNotIn(FICTICIA, texto)

    def test_chave_nao_e_aceita_como_argumento(self):
        codigo, _ = _cli("credentials-set", "--workspace", self.ws, "--provider", "openai", FICTICIA)
        self.assertEqual(codigo, 2)

    def test_exige_workspace_e_provedor_valido(self):
        self.assertEqual(_cli("credentials-status")[0], 2)
        codigo, _ = _cli("credentials-set", "--workspace", self.ws, "--provider", "gemini")
        self.assertEqual(codigo, 2)

    def test_delete_cancelado_mantem_a_credencial(self):
        _cli("credentials-set", "--workspace", self.ws, "--provider", "openai", senhas=[FICTICIA, FICTICIA])
        codigo, _ = _cli("credentials-delete", "--workspace", self.ws, "--provider", "openai", respostas=["n"])
        self.assertEqual(codigo, 2)
        estado = json.loads(_cli("credentials-status", "--workspace", self.ws)[1])["credenciais"]
        self.assertEqual(estado["openai"], "configurada")


if __name__ == "__main__":
    unittest.main()
