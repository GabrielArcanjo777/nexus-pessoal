"""Configuração de produção: endereço público atrás de proxy no mesmo host e cookie Secure."""
from __future__ import annotations

import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agent.auth_runtime import build_auth_service
from agent.dashboard import handler, validate_public_origin
from tests.test_excellence_engine import Ambiente


class PublicOriginValidationTests(unittest.TestCase):
    def test_aceita_https_e_loopback(self):
        self.assertEqual(validate_public_origin("https://nexus.exemplo.test/"), "https://nexus.exemplo.test")
        self.assertEqual(validate_public_origin("http://localhost:9000"), "http://localhost:9000")
        self.assertIsNone(validate_public_origin(""))

    def test_recusa_http_publico_caminho_e_credencial(self):
        for ruim in ("http://nexus.exemplo.test", "https://nexus.exemplo.test/app", "ftp://x",
                     "https://user:pw@nexus.exemplo.test", "https://nexus.exemplo.test?x=1", "nexus.exemplo.test"):
            with self.subTest(origem=ruim), self.assertRaises(ValueError):
                validate_public_origin(ruim)

    def test_cookie_secure_quando_https(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = build_auth_service(Path(tmp), secure_cookie=True)
            try:
                self.assertIn("Secure", auth.cookie_header(None))
            finally:
                auth.close()


class BehindProxyTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente(None)
        self.core = self.amb.core()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(
            self.core.storage, self.amb.vault, csrf_token="tok", public_origin="https://nexus.exemplo.test"))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.core.close()
        self.amb.close()

    def _get(self, host):
        try:
            with urlopen(Request(self.base + "/healthz", headers={"Host": host}), timeout=10) as r:
                return r.status
        except HTTPError as error:
            with error:
                return error.code

    def test_host_publico_declarado_e_aceito_outros_nao(self):
        self.assertEqual(self._get("nexus.exemplo.test"), 200)
        self.assertEqual(self._get("atacante.test"), 403)
        self.assertEqual(self._get(f"127.0.0.1:{self.server.server_port}"), 200)


if __name__ == "__main__":
    unittest.main()
