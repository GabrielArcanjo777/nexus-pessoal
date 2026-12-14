"""O NEXUS roda sem o Obsidian: o vault é só uma pasta de arquivos Markdown.

O Obsidian é um editor possível, nunca um requisito de execução. Estes testes
usam um vault sem a pasta `.obsidian`, editado por escrita direta de arquivo
(como faria qualquer editor), e conferem que importar, atualizar, planejar,
preparar, registrar resposta manual e restaurar funcionam, que o Markdown
continua sendo a fonte do contrato e que nada exige o aplicativo.
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from agent.adapters import ManualProvider
from agent.context_core import ContextPort
from agent.gateway import Gateway, ProviderRegistry
from agent.storage import Storage

CONTRATO = (
    "# AOP — Exemplo\n\n## Contexto\nProjeto editado em qualquer editor de texto.\n\n"
    "## Responsabilidades\nExecutor.\n### Limites\n- Limite ZZ-ORIGINAL: não publicar.\n\n"
    "## Requisitos\n- Funcionar sem Obsidian.\n### Critérios de aceite\n- [ ] Markdown portável.\n\n"
    "## Supervisão humana (HITL)\n- Aprovar publicação.\n"
)
RAIZ = Path(__file__).resolve().parent.parent / "agent"


class SemObsidianTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "notas"  # nome qualquer: não precisa parecer vault do Obsidian
        self.aop = self.vault / "02 - Projetos" / "Exemplo" / "AOP.md"
        self.aop.parent.mkdir(parents=True)
        self.aop.write_text(CONTRATO, encoding="utf-8")
        self.data = self.root / ".ai-agent"
        self.core = ContextPort(Storage(self.data / "agent.db", self.data / "events.jsonl"), vault=self.vault)

    def tearDown(self):
        self.core.close()
        self.tmp.cleanup()

    def test_fluxo_completo_sem_pasta_obsidian(self):
        self.assertFalse((self.vault / ".obsidian").exists())
        self.core.sync()
        pacote = self.core.compile("exemplo", "Revisar o contrato", max_tokens=3000)
        self.assertIn("ZZ-ORIGINAL", " ".join(pacote["sections"]["restricoes"]))
        registry = ProviderRegistry()
        registry.register(ManualProvider())
        gateway = Gateway(self.core, registry)
        prep = gateway.prepare_turn_from_package("manual", "Revisar o contrato", pacote, {}, max_tokens=3000)
        turno = gateway.record_manual_turn(prep["conversation"], "Revisar o contrato", "resposta colada",
                                           prepared_id=prep["id"], max_tokens=3000)
        self.assertEqual(turno["status"], "answered")

    def test_edicao_por_outro_editor_atualiza_sem_duplicar(self):
        self.core.sync()
        antes = len(self.core.storage.list())
        self.aop.write_text(CONTRATO.replace("ZZ-ORIGINAL", "ZZ-EDITADO"), encoding="utf-8")
        relatorio = self.core.sync()
        self.assertFalse(relatorio.get("orphan_scan_skipped"), relatorio)
        self.assertEqual(len(self.core.storage.list()), antes, "edição externa não pode duplicar registros")
        pacote = self.core.compile("exemplo", "Revisar o contrato", max_tokens=3000)
        restricoes = " ".join(pacote["sections"]["restricoes"])
        self.assertIn("ZZ-EDITADO", restricoes)
        self.assertNotIn("ZZ-ORIGINAL", restricoes)

    def test_sincronizacao_nao_escreve_no_markdown(self):
        bytes_antes = self.aop.read_bytes()
        self.core.sync()
        self.core.sync()
        self.assertEqual(self.aop.read_bytes(), bytes_antes, "o Markdown é do humano: sync só lê")
        self.assertEqual(sorted(p.name for p in self.vault.rglob("*") if p.is_file()), ["AOP.md"])

    def test_codigo_nao_chama_o_aplicativo_obsidian(self):
        for arquivo in RAIZ.glob("*.py"):
            texto = arquivo.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"obsidian://", texto), arquivo.name)
            # "obsidian" como rótulo de origem é dado; o que não pode existir é abrir o aplicativo.
            self.assertIsNone(re.search(r"(subprocess|Popen|startfile|webbrowser).{0,120}obsidian", texto, re.I),
                              arquivo.name)


if __name__ == "__main__":
    unittest.main()
