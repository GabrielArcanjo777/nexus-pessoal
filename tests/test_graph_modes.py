"""Visualização da memória: opcional, leve por padrão e só com dados reais.

Requisitos (29/11/2026):
- níveis Automático (padrão), Completo e Econômico; escolha manual guardada;
- Econômico sem animação contínua, sem brilho e sem gradiente redesenhado;
  Automático cai para Econômico com reduced-motion, economia de dados,
  hardware modesto ou bateria baixa, sem benchmark;
- pausa quando a aba está oculta; desenho sob demanda quando parado;
- nada de CDN nem WebGL;
- atividade recente vem do event log real, nunca inventada;
- recorte por projeto não mostra conteúdo de outro projeto;
- o vault é Markdown; o Obsidian é só um editor possível.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent.graph import build_graph, render_html
from agent.state import StateEngine
from agent.storage import Storage

NODE = shutil.which("node")


def _logica_de_modo(html: str) -> str:
    m = re.search(r"/\*MODE_LOGIC_START\*/(.*?)/\*MODE_LOGIC_END\*/", html, re.S)
    if not m:
        raise AssertionError("bloco MODE_LOGIC ausente no template")
    return m.group(1)


class GraphCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.storage = Storage(root / "agent.db", root / "events.jsonl")
        self.state = StateEngine(self.storage)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()


class ModosTests(GraphCase):
    def test_tres_niveis_com_automatico_por_padrao(self):
        html = render_html(build_graph(self.storage))
        for valor in ("auto", "full", "eco"):
            self.assertIn(f'value="{valor}"', html)
        self.assertIn("Automático", html)
        self.assertIn("Econômico", html)
        self.assertIn("Completo", html)
        self.assertIn("nexus.visual.mode", html)  # escolha manual persistida localmente

    def test_sem_cdn_e_sem_webgl(self):
        html = render_html(build_graph(self.storage))
        self.assertIsNone(re.search(r"https?://", html), "a visualização não pode depender de rede")
        self.assertNotIn("webgl", html.lower())

    def test_pausa_quando_oculta_e_desenho_sob_demanda(self):
        html = render_html(build_graph(self.storage))
        self.assertIn("visibilitychange", html)
        self.assertIn("document.hidden", html)
        self.assertIn("requestDraw", html)

    @unittest.skipUnless(NODE, "node não encontrado")
    def test_escolha_automatica_sem_benchmark(self):
        html = render_html(build_graph(self.storage))
        casos = [
            ({"pref": "auto", "reducedMotion": True}, "eco"),
            ({"pref": "auto", "saveData": True}, "eco"),
            ({"pref": "auto", "cores": 2}, "eco"),
            ({"pref": "auto", "memoryGb": 2}, "eco"),
            ({"pref": "auto", "batteryLow": True}, "eco"),
            ({"pref": "auto", "nodes": 5000}, "eco"),
            ({"pref": "auto", "cores": 8, "memoryGb": 16, "nodes": 200}, "full"),
            ({"pref": "auto"}, "full"),
            ({"pref": "full", "reducedMotion": True}, "eco"),  # reduced-motion vence até a escolha manual
            ({"pref": "full", "cores": 2}, "full"),
            ({"pref": "eco", "cores": 16}, "eco"),
            ({"pref": "qualquer"}, "full"),
        ]
        script = _logica_de_modo(html) + "\nconst casos=" + json.dumps(casos) + \
            ";process.stdout.write(JSON.stringify(casos.map(([e])=>chooseMode(e.pref,e))));"
        saida = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(saida.returncode, 0, saida.stderr)
        self.assertEqual(json.loads(saida.stdout), [esperado for _, esperado in casos])

    @unittest.skipUnless(NODE, "node não encontrado")
    def test_script_do_template_e_valido(self):
        html = render_html(build_graph(self.storage))
        js = re.findall(r"<script>(.*?)</script>", html, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write("\n".join(js))
        try:
            saida = subprocess.run([NODE, "--check", f.name], capture_output=True, text=True, timeout=60)
        finally:
            Path(f.name).unlink(missing_ok=True)
        self.assertEqual(saida.returncode, 0, saida.stderr)


class DadosReaisTests(GraphCase):
    def _projeto(self, slug: str, titulo: str, corpo: str):
        return self.state.create("fact", titulo, corpo, scope=f"aop/{slug}", origin="aop",
                                 metadata={"aop_project": slug})

    def test_atividade_recente_vem_do_event_log(self):
        recente = self.state.create("fact", "Criado agora", "x")
        grafo = build_graph(self.storage)
        nos = {n["id"]: n for n in grafo["nodes"]}
        self.assertTrue(nos[recente.id]["recent"])
        self.assertEqual(grafo["stats"]["recent_window_hours"], 24)
        # Sem evento no log, nada é marcado como recente.
        self.storage.event_path.write_text("", encoding="utf-8")
        grafo = build_graph(self.storage)
        self.assertFalse({n["id"]: n for n in grafo["nodes"]}[recente.id]["recent"])

    def test_fluxos_ativos_sao_conversas_realmente_em_envio(self):
        conversa = self.state.create("conversation", "Conversa", "objetivo", status="open")
        self.assertEqual(build_graph(self.storage)["stats"]["active_flows"], 0)
        self.storage.claim(conversa.id, "conversation", "open", "sending")
        self.assertEqual(build_graph(self.storage)["stats"]["active_flows"], 1)

    def test_recorte_por_projeto_nao_traz_outro_projeto(self):
        self._projeto("alfa", "Fato do Alfa", "conteúdo alfa")
        self._projeto("beta", "Segredo do Beta", "conteúdo privado do beta")
        grafo = build_graph(self.storage, project="alfa")
        texto = json.dumps(grafo, ensure_ascii=False)
        self.assertIn("Fato do Alfa", texto)
        self.assertNotIn("Beta", texto)
        self.assertNotIn("privado do beta", texto)

    def test_vault_e_markdown_e_obsidian_e_opcional(self):
        grafo = build_graph(self.storage)
        vault = next(n for n in grafo["nodes"] if n["id"] == "hub:vault")
        self.assertNotIn("Obsidian", vault["label"])
        self.assertIn("Markdown", vault["label"])
        self.assertIn("qualquer editor", vault["detail"])


if __name__ == "__main__":
    unittest.main()
