"""Importação manual de exportações ChatGPT/Claude: detecção, estágio e consolidação.

Regras verificadas aqui:
- só arquivos locais do usuário (JSON ou ZIP oficial) são lidos;
- nada é consolidado sem aprovação humana explícita;
- reexecução do mesmo arquivo não duplica itens;
- a consolidação grava no escopo do projeto escolhido.
"""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from agent.importers.pipeline import ImportPipeline
from agent.importers.sources import _load_json, detect
from agent.integration_api import build_center
from agent.storage import Storage

REQUISITOS = [
    "O sistema deve emitir recibo em até 24 horas para todo pedido pago.",
    "Nunca pode haver cobrança duplicada no mesmo checkout.",
    "Decidimos usar fila assíncrona para disparar os e-mails transacionais.",
]


def conversas_chatgpt() -> list[dict]:
    conversas = []
    for indice, texto in enumerate(REQUISITOS):
        mensagens = [
            {"id": f"u{indice}", "author": {"role": "user"},
             "content": {"content_type": "text", "parts": [texto]},
             "create_time": 1700000000 + indice},
            {"id": f"a{indice}", "author": {"role": "assistant"},
             "content": {"content_type": "text", "parts": ["Registrado no plano do projeto."]},
             "create_time": 1700000001 + indice},
        ]
        conversas.append({
            "id": f"c{indice}", "title": f"Regras de negócio {indice}",
            "create_time": 1700000000 + indice,
            "mapping": {m["id"]: {"id": m["id"], "message": m, "parent": None,
                                  "children": []} for m in mensagens},
            "current_node": mensagens[-1]["id"],
        })
    return conversas


class Ambiente:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # Dados em .ai-agent, como no workspace real: arquivos de exportação ficam fora dela.
        self.storage = Storage(self.root / ".ai-agent" / "nexus.db", self.root / ".ai-agent" / "events.jsonl")

    def close(self):
        self.storage.close()
        self.tmp.cleanup()


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_json_do_chatgpt_e_reconhecido(self):
        arquivo = self.root / "conversations.json"
        arquivo.write_text(json.dumps(conversas_chatgpt()), encoding="utf-8")
        self.assertEqual(detect(arquivo), "chatgpt_export")

    def test_zip_oficial_e_reconhecido_e_lido_sem_extrair(self):
        arquivo = self.root / "conversations.zip"
        with zipfile.ZipFile(arquivo, "w") as pacote:
            pacote.writestr("chatgpt/conversations.json",
                            json.dumps(conversas_chatgpt()))
        self.assertEqual(detect(arquivo), "chatgpt_export")
        dados = _load_json(arquivo)
        self.assertEqual(len(dados), 3)
        self.assertEqual(dados[0]["title"], "Regras de negócio 0")
        # Nada é extraído para o disco.
        self.assertEqual(list(self.root.iterdir()), [arquivo])

    def test_zip_de_exportacao_claude_e_reconhecido(self):
        arquivo = self.root / "claude.zip"
        payload = [{"name": "Conversa", "chat_messages": [
            {"sender": "human", "text": "O checkout deve bloquear cupom expirado.",
             "created_at": "2024-01-01T00:00:00Z"}]}]
        with zipfile.ZipFile(arquivo, "w") as pacote:
            pacote.writestr("conversations.json", json.dumps(payload))
        self.assertEqual(detect(arquivo), "claude_export")

    def test_zip_sem_json_e_ignorado(self):
        arquivo = self.root / "vazio.zip"
        with zipfile.ZipFile(arquivo, "w") as pacote:
            pacote.writestr("leia-me.txt", "nada aqui")
        self.assertIsNone(detect(arquivo))

    def test_arquivo_inexistente_e_ignorado(self):
        self.assertIsNone(detect(self.root / "conversations.json"))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente()
        self.arquivo = self.amb.root / "conversations.json"
        self.arquivo.write_text(json.dumps(conversas_chatgpt()), encoding="utf-8")

    def tearDown(self):
        self.amb.close()

    def test_estagia_sem_consolidar(self):
        pipeline = ImportPipeline(self.amb.storage)
        report = pipeline.run(self.arquivo, project="projeto-a")
        self.assertTrue(report["available"])
        self.assertEqual(report["source_type"], "chatgpt_export")
        self.assertGreaterEqual(report["staged"], 1)
        itens = pipeline.items(batch=report["batch"], status="staged")
        self.assertTrue(itens)
        self.assertEqual({item["project"] for item in itens}, {"projeto-a"})
        self.assertEqual(self.amb.storage.list(kind="requirement"), [])
        self.assertEqual(self.amb.storage.list(kind="decision"), [])

    def test_reexecutar_o_mesmo_arquivo_nao_duplica(self):
        pipeline = ImportPipeline(self.amb.storage)
        primeira = pipeline.run(self.arquivo, project="projeto-a")
        segunda = pipeline.run(self.arquivo, project="projeto-a")
        self.assertIn("note", segunda)
        self.assertEqual(segunda["staged"], 0)
        self.assertEqual(segunda["files_changed"], 0)
        total = len(pipeline.items(batch=primeira["batch"], status="staged"))
        self.assertEqual(total, primeira["staged"])

    def test_decisao_sem_humano_e_recusada(self):
        pipeline = ImportPipeline(self.amb.storage)
        report = pipeline.run(self.arquivo, project="projeto-a")
        with self.assertRaises(PermissionError):
            pipeline.decide(batch=report["batch"], approve=True, human=False)

    def test_aprovacao_consolida_no_escopo_do_projeto(self):
        pipeline = ImportPipeline(self.amb.storage)
        report = pipeline.run(self.arquivo, project="projeto-a")
        resultado = pipeline.decide(batch=report["batch"], approve=True,
                                    human=True, decided_by="tester",
                                    project="projeto-a")
        self.assertGreaterEqual(resultado["decided"], 1)
        entidades = self.amb.storage.list(kind="requirement")
        self.assertTrue(entidades)
        for entidade in entidades:
            self.assertEqual(entidade.scope, "aop/projeto-a")
            self.assertEqual(entidade.metadata["review"], "approved")
            self.assertEqual(entidade.metadata["approved_by"], "tester")

    def test_projeto_diferente_nao_consolida_itens_de_outro(self):
        pipeline = ImportPipeline(self.amb.storage)
        report = pipeline.run(self.arquivo, project="projeto-a")
        resultado = pipeline.decide(batch=report["batch"], approve=True,
                                    human=True, project="projeto-b")
        self.assertEqual(resultado["decided"], 0)
        self.assertEqual(self.amb.storage.list(kind="requirement"), [])


class CenterImportTests(unittest.TestCase):
    def setUp(self):
        self.amb = Ambiente()
        self.arquivo = self.amb.root / "conversations.json"
        self.arquivo.write_text(json.dumps(conversas_chatgpt()), encoding="utf-8")
        self.center = build_center(self.amb.storage, owner="alice")
        self.center.configure("chatgpt_export", config={"export_path": str(self.arquivo)})
        self.center.authorize("chatgpt_export")

    def tearDown(self):
        self.amb.close()

    def test_import_e_sempre_marcado_como_manual_e_pendente(self):
        resultado = self.center.execute("chatgpt_export", "import",
                                        {"project": "projeto-a"}, approved=True)
        dados = resultado["data"]
        self.assertEqual(dados["mode"], "manual_import")
        self.assertFalse(dados["automatic_sync"])
        self.assertTrue(dados["pending_review"])
        self.assertTrue(dados["staged_preview"])
        self.assertFalse(self.amb.storage.list(kind="requirement"))
        self.assertIn("approve=true", dados["next_step"])

    def test_import_somente_consolidante_com_aprovacao_explicita(self):
        primeiro = self.center.execute("chatgpt_export", "import",
                                       {"project": "projeto-a"}, approved=True)["data"]
        segundo = self.center.execute(
            "chatgpt_export", "import",
            {"project": "projeto-a", "approve": True, "batch": primeiro["batch"]},
            approved=True)["data"]
        self.assertFalse(segundo["pending_review"])
        self.assertGreaterEqual(segundo["consolidated"]["decided"], 1)
        self.assertTrue(self.amb.storage.list(kind="requirement"))

    def test_import_exige_aprovacao_humana_como_escrita(self):
        with self.assertRaises(Exception) as ctx:
            self.center.execute("chatgpt_export", "import",
                                {"project": "projeto-a"}, approved=False)
        self.assertEqual(getattr(ctx.exception, "kind", None), "approval_required")
        self.assertFalse(self.amb.storage.list(kind="requirement"))

    def test_export_path_ausente_e_erro_honesto(self):
        from agent.integration_api import _make_import_handler
        handler = _make_import_handler(self.amb.storage)
        with self.assertRaises(Exception) as ctx:
            handler({}, {"project": "projeto-a"})
        self.assertIn("export_path", str(ctx.exception))
        self.assertEqual(getattr(ctx.exception, "kind", None), "configuration_incomplete")

    def test_arquivo_apagado_responde_not_found(self):
        self.arquivo.unlink()
        with self.assertRaises(Exception) as ctx:
            self.center.execute("chatgpt_export", "import", {}, approved=True)
        self.assertIn("não encontrado", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
