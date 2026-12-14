"""Contrato do Storage nos dois backends (SQLite e PostgreSQL), RLS e migração.

Os cenários de contrato rodam igual nos dois bancos. Os de PostgreSQL só rodam com
`NEXUS_TEST_DATABASE_URL` (papel da aplicação, sem BYPASSRLS) e
`NEXUS_TEST_DATABASE_OWNER_URL` (dono do schema) definidos — ver scripts/dev_postgres.sh.
"""
from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path

from agent.models import Entity
from agent.request_context import actor_scope
from agent.storage import Storage

PG_URL = os.environ.get("NEXUS_TEST_DATABASE_URL")
PG_OWNER = os.environ.get("NEXUS_TEST_DATABASE_OWNER_URL")
SEGREDO = "sk-ant-api03-" + "A" * 40


class StorageContract:
    """Cenários que todo backend precisa cumprir. Subclasses definem `make()`."""

    def make(self, org: str = "org_contract"):
        raise NotImplementedError

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = self.make()

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_salvar_e_ler_mascara_segredo(self):
        self.storage.save(Entity(id="FACT-900", kind="fact", title="Chave", body=f"token {SEGREDO}",
                                 tags=["a"], metadata={"k": SEGREDO}))
        lido = self.storage.get("FACT-900")
        self.assertEqual(lido.title, "Chave")
        self.assertNotIn(SEGREDO, lido.body)
        self.assertNotIn(SEGREDO, str(lido.metadata))

    def test_next_id_incrementa(self):
        a, b = self.storage.next_id("task"), self.storage.next_id("task")
        self.assertEqual(int(b.split("-")[1]), int(a.split("-")[1]) + 1)

    def test_claim_e_compare_and_set(self):
        self.storage.save(Entity(id="TASK-901", kind="task", title="t", status="prepared"))
        self.assertIsNotNone(self.storage.claim("TASK-901", "task", "prepared", "claimed"))
        self.assertIsNone(self.storage.claim("TASK-901", "task", "prepared", "claimed"))
        self.assertEqual(len(self.storage.versions("TASK-901")), 2)

    def test_list_por_prefixo_de_escopo(self):
        self.storage.save(Entity(id="FACT-902", kind="fact", title="a", scope="aop/proj"))
        self.storage.save(Entity(id="FACT-903", kind="fact", title="b", scope="aop/proj/sub"))
        self.storage.save(Entity(id="FACT-904", kind="fact", title="c", scope="aop/projeto"))
        ids = {e.id for e in self.storage.list(scope_prefix="aop/proj")}
        self.assertEqual(ids, {"FACT-902", "FACT-903"})

    def test_busca_textual_ignora_acento_e_aceita_prefixo(self):
        self.storage.save(Entity(id="DEC-905", kind="decision", title="Sincronização do cofre", body="detalhes"))
        self.storage.save(Entity(id="DEC-906", kind="decision", title="Outro assunto", body="nada"))
        ids = [i for i, _ in self.storage.fts('"sincronizacao"* OR "cofre"')]
        self.assertIn("DEC-905", ids)
        self.assertNotIn("DEC-906", ids)

    def test_evento_com_ator_e_reconstrucao(self):
        with actor_scope({"user_id": "usr_1", "org_id": "org_1"}):
            self.storage.save(Entity(id="FACT-907", kind="fact", title="x"))
        evento = [e for e in self.storage.events() if e.get("entity_id") == "FACT-907"][-1]
        self.assertEqual(evento["actor"]["user_id"], "usr_1")
        self.assertIn("FACT-907", self.storage.reconstruct())
        self.assertTrue(self.storage.integrity()["ok"])

    def test_cache_e_vetor(self):
        self.storage.cache_put("k1", "resultado", "[]", "{}")
        self.assertEqual(self.storage.cache_get("k1")["result"], "resultado")
        self.storage.vector_put("FACT-908", "h1", "[0.1]")
        self.assertEqual(self.storage.vector_get("FACT-908")["content_hash"], "h1")

    def test_reopen_ve_os_mesmos_dados(self):
        self.storage.save(Entity(id="FACT-909", kind="fact", title="persistido"))
        outro = self.storage.reopen()
        try:
            self.assertEqual(outro.get("FACT-909").title, "persistido")
            self.assertEqual(outro.health(), "ok")
        finally:
            outro.close()


class SQLiteContractTests(StorageContract, unittest.TestCase):
    def make(self, org: str = "org_contract"):
        root = Path(self.tmp.name)
        return Storage(root / "agent.db", root / "events.jsonl")


@unittest.skipUnless(PG_URL and PG_OWNER, "PostgreSQL de teste não configurado (scripts/dev_postgres.sh)")
class PostgresContractTests(StorageContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.pg_storage import apply_schema
        apply_schema(PG_OWNER)

    def make(self, org: str | None = None):
        from agent.pg_storage import PostgresStorage
        self.org = org or f"org_{uuid.uuid4().hex[:12]}"
        return PostgresStorage(PG_URL, self.org, data_dir=Path(self.tmp.name))


@unittest.skipUnless(PG_URL and PG_OWNER, "PostgreSQL de teste não configurado (scripts/dev_postgres.sh)")
class RowLevelSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.pg_storage import apply_schema
        apply_schema(PG_OWNER)

    def setUp(self):
        from agent.pg_storage import PostgresStorage
        self.tmp = tempfile.TemporaryDirectory()
        self.org_a, self.org_b = f"org_{uuid.uuid4().hex[:10]}", f"org_{uuid.uuid4().hex[:10]}"
        self.a = PostgresStorage(PG_URL, self.org_a, data_dir=Path(self.tmp.name))
        self.b = PostgresStorage(PG_URL, self.org_b, data_dir=Path(self.tmp.name))
        self.a.save(Entity(id="PROJ-001", kind="project", title="Segredo da A"))

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.tmp.cleanup()

    def test_mesmo_id_em_outra_organizacao_nao_colide_nem_vaza(self):
        self.assertIsNone(self.b.get("PROJ-001"))
        self.b.save(Entity(id="PROJ-001", kind="project", title="Projeto da B"))
        self.assertEqual(self.a.get("PROJ-001").title, "Segredo da A")
        self.assertEqual([e.title for e in self.b.list()], ["Projeto da B"])
        self.assertEqual([i for i, _ in self.b.fts("segredo")], [])

    def test_banco_recusa_mesmo_sem_filtro_da_aplicacao(self):
        import psycopg
        with psycopg.connect(PG_URL) as conn, conn.cursor() as cur:
            cur.execute("SELECT set_config('nexus.org_id', %s, true)", (self.org_b,))
            cur.execute("SELECT count(*) FROM entities WHERE org_id = %s", (self.org_a,))
            self.assertEqual(cur.fetchone()[0], 0)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                cur.execute("""INSERT INTO entities(org_id,id,kind,title,body,status,scope,origin,tags,relations,
                               metadata,created_at,updated_at) VALUES (%s,'X-1','fact','t','','active','p','u',
                               '[]','[]','{}','a','a')""", (self.org_a,))

    def test_sem_organizacao_definida_nada_aparece(self):
        import psycopg
        with psycopg.connect(PG_URL) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM entities")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_papel_da_aplicacao_nao_desliga_a_rls(self):
        import psycopg
        with psycopg.connect(PG_URL) as conn, conn.cursor() as cur:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                cur.execute("ALTER TABLE entities DISABLE ROW LEVEL SECURITY")


@unittest.skipUnless(PG_URL and PG_OWNER, "PostgreSQL de teste não configurado (scripts/dev_postgres.sh)")
class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.pg_storage import apply_schema
        apply_schema(PG_OWNER)

    def test_migracao_confere_hash_e_nao_sobrescreve(self):
        from agent.pg_migrate import migrate_sqlite_to_postgres
        from agent.pg_storage import PostgresStorage
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / ".ai-agent"
            fonte = Storage(data / "agent.db", data / "events.jsonl")
            fonte.save(Entity(id="DEC-001", kind="decision", title="Decisão acentuada ção", tags=["x"],
                              metadata={"n": 1}))
            fonte.save(Entity(id="DEC-001", kind="decision", title="Decisão revisada"))
            fonte.next_id("task")
            fonte.metric("tokens", 12.5, {"origem": "teste"})
            fonte.vector_put("DEC-001", "h", "[0.5]")
            fonte.close()
            antes = (data / "agent.db").read_bytes()
            org = f"org_{uuid.uuid4().hex[:10]}"
            relatorio = migrate_sqlite_to_postgres(data, PG_URL, org)
            self.assertTrue(relatorio["ok"], relatorio)
            self.assertTrue(all(t["match"] for t in relatorio["tables"].values()))
            self.assertEqual(relatorio["tables"]["entity_versions"]["target"]["rows"], 2)
            self.assertEqual((data / "agent.db").read_bytes(), antes, "a origem não pode mudar")
            destino = PostgresStorage(PG_URL, org, data_dir=Path(tmp))
            try:
                self.assertEqual(destino.get("DEC-001").title, "Decisão revisada")
                self.assertEqual(destino.next_id("task"), "TASK-002")
                self.assertIn("DEC-001", [i for i, _ in destino.fts("decisao")])
            finally:
                destino.close()
            de_novo = migrate_sqlite_to_postgres(data, PG_URL, org)
            self.assertFalse(de_novo["ok"])
            self.assertIn("já tem entidades", de_novo["error"])


@unittest.skipUnless(PG_URL and PG_OWNER, "PostgreSQL de teste não configurado (scripts/dev_postgres.sh)")
class PostgresPanelTests(unittest.TestCase):
    """O painel inteiro (login, escrita, leitura, healthz) sobre o PostgreSQL."""

    @classmethod
    def setUpClass(cls):
        from agent.pg_storage import apply_schema
        apply_schema(PG_OWNER)

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer

        from agent.auth import AuthService
        from agent.dashboard import handler
        from agent.storage import open_storage
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name) / ".ai-agent"
        data.mkdir()
        self.auth = AuthService(data / "auth.db", development=True, open_registration=False)
        self.auth.bootstrap_owner("dono@nexus.test", "ficticio-senha-longa-1", display_name="Dono")
        self.storage = open_storage(data, database_url=PG_URL)
        self.assertEqual(self.storage.backend, "postgres")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.storage, None, csrf_token="pg-csrf",
                                                                    auth_service=self.auth))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.storage.close()
        self.auth.close()
        self.tmp.cleanup()

    def _req(self, method, path, payload=None, cookie=None):
        import json
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        headers = {"Origin": self.base, "X-Nexus-CSRF": "pg-csrf", "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            with urlopen(Request(self.base + path, data=data, headers=headers, method=method), timeout=30) as r:
                return r.status, r.headers, json.loads(r.read() or b"null")
        except HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def test_login_escrita_e_leitura_no_postgres(self):
        status, headers, _ = self._req("POST", "/api/auth/login",
                                       {"email": "dono@nexus.test", "password": "ficticio-senha-longa-1"})
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, body = self._req("POST", "/api/projects", {"name": "Projeto no Postgres", "description": "pg"},
                                    cookie=cookie)
        self.assertIn(status, (200, 201), body)
        status, _, projetos = self._req("GET", "/api/projects", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Projeto no Postgres", json_text(projetos))
        status, _, saude = self._req("GET", "/healthz")
        self.assertEqual((status, saude["database"]), (200, "ok"))
        eventos = [e for e in self.storage.events() if e.get("actor")]
        self.assertTrue(eventos and eventos[-1]["actor"]["org_id"] == self.storage.org_id)


def json_text(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
