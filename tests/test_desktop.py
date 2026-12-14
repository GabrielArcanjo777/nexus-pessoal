"""Aplicativo de desktop: pasta de dados, abertura do banco, guardas HTTP e fallback."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from agent import desktop
from agent.state import StateEngine
from agent.storage import Storage


class HomeTests(unittest.TestCase):
    def test_nexus_home_define_a_pasta_de_dados(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"NEXUS_HOME": tmp}):
            self.assertEqual(desktop.default_home(), Path(tmp).resolve())

    @unittest.skipUnless(os.name == "posix", "permissões POSIX")
    def test_pasta_de_dados_so_acessivel_pelo_dono(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            data = desktop.prepare_home(home)
            self.assertEqual(home.stat().st_mode & 0o777, 0o700)
            self.assertEqual(data, home / ".ai-agent")
            self.assertTrue(data.is_dir())


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = desktop.prepare_home(Path(self.tmp.name) / "home")

    def tearDown(self):
        self.tmp.cleanup()

    def test_banco_novo_e_criado_e_reaberto(self):
        desktop.open_storage(self.data).close()
        storage = desktop.open_storage(self.data)
        try:
            self.assertEqual(storage.pending_migrations, [])
        finally:
            storage.close()
        self.assertFalse((self.data / "backups").exists(), "banco novo não precisa de backup")

    def test_migracao_pendente_so_roda_depois_de_backup_verificado(self):
        storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        StateEngine(storage).create("fact", "Dado legado", "precisa sobreviver à atualização")
        storage.connection.execute("PRAGMA user_version=0")
        storage.connection.commit()
        storage.close()

        storage = desktop.open_storage(self.data)
        try:
            self.assertEqual(storage.pending_migrations, [])
            self.assertTrue(any(e.title == "Dado legado" for e in storage.list(kind="fact")))
        finally:
            storage.close()
        backups = list((self.data / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertIn("pre-migracao", backups[0].name)
        conexao = sqlite3.connect(self.data / "agent.db")
        try:
            self.assertGreater(conexao.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            conexao.close()

    def test_backup_invalido_recusa_a_migracao(self):
        storage = Storage(self.data / "agent.db", self.data / "events.jsonl")
        StateEngine(storage).create("fact", "Dado legado", "não pode ser migrado sem backup")
        storage.connection.execute("PRAGMA user_version=0")
        storage.connection.commit()
        storage.close()
        with mock.patch("agent.memory.MemoryService.verify_backup", return_value={"ok": False}):
            with self.assertRaises(desktop.MigracaoRecusada):
                desktop.open_storage(self.data)
        conexao = sqlite3.connect(self.data / "agent.db")
        try:
            self.assertEqual(conexao.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            conexao.close()


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = desktop.prepare_home(Path(cls.tmp.name) / "home")
        cls.storage = desktop.open_storage(data)
        cls.server, cls.url = desktop.build_server(cls.storage, data)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.storage.close()
        cls.tmp.cleanup()

    def _req(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_porta_efemera_no_loopback(self):
        self.assertEqual(self.url, f"http://127.0.0.1:{self.port}/")
        self.assertNotEqual(self.port, 8766)

    def test_painel_abre_sem_login(self):
        status, body = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"NEXUS", body)

    def test_post_sem_token_csrf_e_recusado(self):
        status, _ = self._req("POST", "/api/projects", headers={
            "Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json"}, body=json.dumps({"name": "x"}))
        self.assertEqual(status, 403)

    def test_host_estranho_e_recusado(self):
        status, _ = self._req("GET", "/", headers={"Host": "evil.example:80"})
        self.assertNotEqual(status, 200)


class WindowTests(unittest.TestCase):
    def test_sem_pywebview_cai_para_o_navegador(self):
        with mock.patch.dict(sys.modules, {"webview": None}):
            self.assertFalse(desktop._open_native_window("http://127.0.0.1:1/"))

    def test_backend_grafico_ausente_cai_para_o_navegador(self):
        falso = mock.Mock()
        falso.start.side_effect = RuntimeError("sem Qt/GTK")
        with mock.patch.dict(sys.modules, {"webview": falso}), mock.patch("sys.stderr"):
            self.assertFalse(desktop._open_native_window("http://127.0.0.1:1/"))


if __name__ == "__main__":
    unittest.main()
