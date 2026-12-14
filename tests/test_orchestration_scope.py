"""A orquestração verifica o que mudou no disco, não o que o agente diz.

Revisão de integração: um agente que editava fora do escopo e não avisava
terminava como concluído; o que avisava ficava como falha, mas o arquivo
continuava alterado.
"""
import tempfile
import unittest
from pathlib import Path

from agent.agent_orchestration import AgentCoordinator, ParallelGroup, Plan, ReviewStep, SubTask

JUSTIFICATIVA = "subtarefas independentes em arquivos distintos; ganho de tempo real"


def _sub(sid, agent, writes):
    return SubTask(id=sid, agent=agent, role="executor", objective=f"editar {writes}", project="p", writes=writes)


def _aceita(payload, ctx):
    return {"verdict": "accept", "notes": "ok"}


class EscopoVerificadoNoDiscoTests(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp())
        (self.raiz / "a.py").write_text("a original")
        (self.raiz / "b.py").write_text("b original")
        (self.raiz / "protegido.txt").write_text("nao mexer")

    def _plano(self, tid, *subs, paralelo=()):
        return Plan(task_id=tid, objective="ajustar arquivos", project="p", subtasks=tuple(subs),
                    review=ReviewStep(agent="rev"), parallel=paralelo)

    def _rodar(self, plano, agentes):
        c = AgentCoordinator({**agentes, "rev": _aceita}, workspace=self.raiz)
        return c.run(plano)

    def test_edicao_silenciosa_fora_do_escopo_falha_e_e_desfeita(self):
        def silencioso(payload, ctx):
            (self.raiz / "a.py").write_text("a novo")
            (self.raiz / "protegido.txt").write_text("ALTERADO")
            return {"output": "ok", "files": ["a.py"]}
        r = self._rodar(self._plano("t1", _sub("s1", "ag1", ("a.py",))), {"ag1": silencioso})
        self.assertEqual(r["subtasks"]["s1"]["status"], "failed")
        self.assertEqual((self.raiz / "protegido.txt").read_text(), "nao mexer")

    def test_arquivo_criado_fora_do_escopo_e_removido(self):
        def cria(payload, ctx):
            (self.raiz / "intruso.py").write_text("x")
            return {"output": "ok", "files": []}
        r = self._rodar(self._plano("t2", _sub("s1", "ag1", ("a.py",))), {"ag1": cria})
        self.assertEqual(r["subtasks"]["s1"]["status"], "failed")
        self.assertFalse((self.raiz / "intruso.py").exists())

    def test_arquivo_apagado_fora_do_escopo_e_restaurado(self):
        def apaga(payload, ctx):
            (self.raiz / "protegido.txt").unlink()
            return {"output": "ok", "files": []}
        self._rodar(self._plano("t3", _sub("s1", "ag1", ("a.py",))), {"ag1": apaga})
        self.assertEqual((self.raiz / "protegido.txt").read_text(), "nao mexer")

    def test_edicao_no_escopo_conclui_e_registra_os_arquivos_reais(self):
        def certo(payload, ctx):
            (self.raiz / "a.py").write_text("a novo")
            return {"output": "ok", "files": []}  # nao avisou: o registro vem do disco
        r = self._rodar(self._plano("t4", _sub("s1", "ag1", ("a.py",))), {"ag1": certo})
        self.assertEqual(r["subtasks"]["s1"]["status"], "completed")
        self.assertEqual(list(r["subtasks"]["s1"]["files"]), ["a.py"])
        self.assertTrue(r["scope_verified"])

    def test_lote_paralelo_com_invasao_desfaz_so_o_que_saiu_do_escopo(self):
        def bom(payload, ctx):
            (self.raiz / "a.py").write_text("a novo")
            return {"output": "ok", "files": ["a.py"]}
        def invasor(payload, ctx):
            (self.raiz / "b.py").write_text("b novo")
            (self.raiz / "protegido.txt").write_text("ALTERADO")
            return {"output": "ok", "files": ["b.py"]}
        plano = self._plano("t5", _sub("s1", "ag1", ("a.py",)), _sub("s2", "ag2", ("b.py",)),
                            paralelo=(ParallelGroup(("s1", "s2"), "speed", JUSTIFICATIVA),))
        r = self._rodar(plano, {"ag1": bom, "ag2": invasor})
        self.assertEqual((self.raiz / "protegido.txt").read_text(), "nao mexer")
        self.assertEqual(r["status"], "failed")
        self.assertEqual((self.raiz / "a.py").read_text(), "a novo")

    def test_sem_workspace_o_resultado_declara_escopo_nao_verificado(self):
        c = AgentCoordinator({"ag1": lambda p, ctx: {"output": "ok", "files": ["a.py"]}, "rev": _aceita})
        r = c.run(self._plano("t6", _sub("s1", "ag1", ("a.py",))))
        self.assertFalse(r["scope_verified"])


if __name__ == "__main__":
    unittest.main()
