"""Homologação do ciclo de vida de um workspace, em diretório isolado.

Importa um vault fictício, trabalha (conversa preparada e enviada a um provedor
mock), fecha, reabre, reconstrói pelo event log, faz backup, verifica, restaura e
confere a consistência em cada passo. Banco, event log e vault reais ficam fora:
este teste nunca recebe caminho do workspace histórico.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent.adapters import MockProvider
from agent.context_core import ContextPort
from agent.gateway import Gateway, ProviderRegistry
from agent.memory import ApprovalRequired, MemoryService
from agent.storage import Storage

CONTRATOS = {
    "Alfa": "# AOP — Alfa\n\n## Contexto\nProjeto Alfa.\n\n## Responsabilidades\nExecutor.\n"
            "### Limites\n- Não publicar.\n\n## Requisitos\n- Exportar CSV.\n"
            "### Critérios de aceite\n- [ ] CSV válido.\n\n## Supervisão humana (HITL)\n- Aprovar publicação.\n",
    "Beta": "# AOP — Beta\n\n## Contexto\nProjeto Beta.\n\n## Responsabilidades\nExecutor.\n"
            "### Limites\n- Não apagar dados.\n\n## Requisitos\n- Gerar relatório.\n"
            "### Critérios de aceite\n- [ ] Relatório revisado.\n\n## Supervisão humana (HITL)\n- Aprovar exclusão.\n",
}


def _snapshot(storage: Storage) -> dict:
    """Estado lógico comparável: entidades por id com status e hash de conteúdo."""
    from agent.storage import content_hash
    return {e.id: (e.kind, e.status, content_hash(e)) for e in storage.list()}


class _WorkspaceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        for nome, contrato in CONTRATOS.items():
            pasta = self.vault / "02 - Projetos" / nome
            pasta.mkdir(parents=True)
            (pasta / "AOP.md").write_text(contrato, encoding="utf-8")
        self.data = self.root / "workspace" / ".ai-agent"

    def tearDown(self):
        self.tmp.cleanup()

    def _abrir(self) -> ContextPort:
        return ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.vault)


class WorkspaceHomologationTests(_WorkspaceBase):
    def test_importar_fechar_reabrir_reconstruir_backup_e_restaurar(self):
        # 1. Importação.
        core = self._abrir()
        sync = core.sync()
        self.assertFalse(sync.get("orphan_scan_skipped"), sync)
        slugs = {p["slug"] for p in core.projects()}
        self.assertTrue({"alfa", "beta"} <= slugs, slugs)

        # Segunda sincronização é idempotente: nada novo, nada órfão.
        antes = _snapshot(core.storage)
        core.sync()
        self.assertEqual(_snapshot(core.storage), antes)

        # 2. Trabalho real pelo fluxo preparado.
        registry = ProviderRegistry()
        registry.register(MockProvider(reply="resposta do mock"))
        gateway = Gateway(core, registry)
        pacote = core.compile("alfa", "Exportar o CSV", max_tokens=3000)
        prepared = gateway.prepare_turn_from_package("mock", "Exportar o CSV", pacote, {"p": 1}, max_tokens=3000)
        turno = gateway.send_turn(prepared["conversation"], "mock", "Exportar o CSV",
                                  max_tokens=3000, prepared_id=prepared["id"])
        self.assertEqual(turno["status"], "answered")
        estado_trabalhado = _snapshot(core.storage)
        self.assertEqual(core.integrity()["problems"], [])
        core.close()

        # 3. Reabertura: o mesmo estado, conversa e turno preservados.
        core = self._abrir()
        self.assertEqual(_snapshot(core.storage), estado_trabalhado)
        conversa = Gateway(core, registry).conversation(prepared["conversation"])
        self.assertEqual([t["index"] for t in conversa["turns"]], [1])
        self.assertEqual(conversa["turns"][0]["prompt_sent"], prepared["prompt"])
        self.assertEqual(core.storage.connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

        # 4. O event log reconstrói o mesmo estado lógico.
        reconstruido = core.storage.reconstruct()
        self.assertEqual(set(reconstruido), set(estado_trabalhado))
        for entidade_id, dados in reconstruido.items():
            self.assertEqual(dados["status"], estado_trabalhado[entidade_id][1], entidade_id)

        # 5. Backup verificável.
        backup = core.backup(self.root / "backups", include_vault=False, label="homologacao")
        verificacao = MemoryService.verify_backup(backup["path"])
        self.assertTrue(verificacao["ok"], verificacao)
        self.assertEqual(verificacao["entities"], len(estado_trabalhado))

        # 6. Mudança posterior ao backup, depois restauração com aprovação humana.
        core.memory.state.create("fact", "Depois do backup", body="não deve sobreviver")
        with self.assertRaises(ApprovalRequired) as pedido:
            core.memory.restore(backup["path"], self.data.parent, human=True)
        core.memory.decide_approval(pedido.exception.approval.id, True, "humano-teste", human=True)
        resultado = core.memory.restore(backup["path"], self.data.parent, human=True)
        self.assertTrue(Path(resultado["safety_backup"]).exists())

        # 7. Reabertura pós-restauração: estado do backup, íntegro, utilizável.
        core = self._abrir()
        try:
            restaurado = _snapshot(core.storage)
            self.assertEqual(set(restaurado), set(estado_trabalhado))
            self.assertNotIn("Depois do backup", [e.title for e in core.storage.list()])
            self.assertEqual(core.integrity()["problems"], [])
            novo = core.compile("beta", "Gerar o relatório", max_tokens=3000)
            self.assertEqual(novo["project"]["slug"], "beta")
        finally:
            core.close()

    def test_banco_nunca_e_aberto_fora_do_diretorio_temporario(self):
        core = self._abrir()
        try:
            caminho = Path(core.storage.db_path).resolve()
            self.assertTrue(str(caminho).startswith(str(self.root.resolve())), caminho)
        finally:
            core.close()


class IsolamentoEReferenciasTests(_WorkspaceBase):
    """Projetos não se contaminam e toda referência aponta para algo que existe."""

    def _trabalhar(self):
        core = self._abrir()
        core.sync()
        registry = ProviderRegistry()
        registry.register(MockProvider(reply="resposta"))
        gateway = Gateway(core, registry)
        enviados = {}
        for slug, objetivo in (("alfa", "Exportar o CSV"), ("beta", "Gerar o relatório")):
            pacote = core.compile(slug, objetivo, max_tokens=3000)
            prep = gateway.prepare_turn_from_package("mock", objetivo, pacote, {"p": slug}, max_tokens=3000)
            gateway.send_turn(prep["conversation"], "mock", objetivo, max_tokens=3000, prepared_id=prep["id"])
            enviados[slug] = prep
        return core, gateway, enviados

    def test_contexto_e_busca_de_um_projeto_nao_trazem_o_outro(self):
        core, _, enviados = self._trabalhar()
        try:
            alfa = core.compile("alfa", "Exportar o CSV", max_tokens=3000)
            texto = json.dumps(alfa["sections"], ensure_ascii=False)
            self.assertIn("Exportar CSV", texto)
            self.assertNotIn("Projeto Beta", texto)
            self.assertNotIn("Não apagar dados", texto)
            self.assertNotIn("Beta", enviados["alfa"]["prompt"])
            for hit in core.search("relatório", project="alfa"):
                self.assertNotIn("beta", str(hit.get("scope", "")))
        finally:
            core.close()

    def test_conversa_de_um_projeto_recusa_pacote_de_outro(self):
        core, gateway, enviados = self._trabalhar()
        try:
            pacote_beta = core.compile("beta", "Outra pergunta", max_tokens=3000)
            with self.assertRaises(ValueError):
                gateway.prepare_turn_from_package("mock", "Outra pergunta", pacote_beta, {},
                                                  conversation_id=enviados["alfa"]["conversation"],
                                                  max_tokens=3000)
        finally:
            core.close()

    def test_toda_referencia_do_fluxo_aponta_para_entidade_existente(self):
        core, _, _ = self._trabalhar()
        try:
            por_id = {e.id: e for e in core.storage.list()}
            esperado = {"turn": ("conversation", "conversation"), "execution": ("turn", "turn"),
                        "prepared_context": ("conversation", "conversation")}
            conferidas = 0
            for entidade in por_id.values():
                if entidade.kind not in esperado:
                    continue
                chave, tipo = esperado[entidade.kind]
                alvo = por_id.get(entidade.metadata.get(chave))
                self.assertIsNotNone(alvo, f"{entidade.id}.{chave} aponta para o nada")
                self.assertEqual(alvo.kind, tipo, entidade.id)
                self.assertEqual(alvo.scope, entidade.scope, f"{entidade.id} cruza projetos")
                for relacionado in entidade.relations:
                    self.assertIn(relacionado, por_id, f"{entidade.id} → {relacionado}")
                conferidas += 1
            self.assertGreaterEqual(conferidas, 6)
        finally:
            core.close()


class QuedaDuranteEscritaTests(unittest.TestCase):
    """Processo que morre no meio de uma linha do events.jsonl."""

    def test_linha_cortada_nao_engole_o_proximo_evento(self):
        from agent.state import StateEngine
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as pasta:
            data = Path(pasta) / ".ai-agent"
            storage = Storage(data / "agent.db", data / "events.jsonl")
            StateEngine(storage).create("fact", "Antes da queda", "ok")
            storage.close()
            with (data / "events.jsonl").open("a", encoding="utf-8") as log:
                log.write('{"event": "fact_created", "entity_id": "FACT-9')  # sem fim de linha
            storage = Storage(data / "agent.db", data / "events.jsonl")
            try:
                depois = StateEngine(storage).create("fact", "Depois da queda", "precisa estar no log")
                ids = {e.get("entity_id") for e in storage.events()}
                self.assertIn(depois.id, ids, "o evento seguinte à queda se perdeu")
                self.assertIn(depois.id, storage.reconstruct())
            finally:
                storage.close()


class EsquemaSemEscritaEmLeituraTests(unittest.TestCase):
    """Ler o aprendizado não pode alterar o esquema do banco do workspace."""

    def test_backend_sqlite_so_cria_tabela_na_primeira_escrita(self):
        from agent.adaptive_learning import ExecutionRecord, SQLiteHistoryBackend
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as pasta:
            caminho = Path(pasta) / "agent.db"
            sqlite3.connect(caminho).close()
            backend = SQLiteHistoryBackend(caminho)
            self.assertEqual(backend.records(), [])
            self.assertEqual(backend.delete(["x"]), 0)
            with self.assertRaises(KeyError):
                backend.replace(ExecutionRecord("x", "2026-11-29T12:00:00+00:00", "p", "m", "c", "d", "simples", "s"))
            tabelas = {r[0] for r in sqlite3.connect(caminho).execute("select name from sqlite_master")}
            self.assertNotIn("nexus_learning_records", tabelas)

            backend.append(ExecutionRecord("x", "2026-11-29T12:00:00+00:00", "p", "m", "c", "d", "simples", "s"))
            self.assertEqual(len(SQLiteHistoryBackend(caminho).records()), 1)


if __name__ == "__main__":
    unittest.main()
