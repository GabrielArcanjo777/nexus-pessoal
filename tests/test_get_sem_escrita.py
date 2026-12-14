"""Tarefa B2: rotas GET do painel não podem gravar no banco.

`GET /api/plan` e `GET /api/compile` passam pelo compilador de contexto, e
`TaskContextCompiler._pack` gravava a métrica `task_context_tokens` a cada
chamada. Estes testes provam, por hash dos arquivos, que o caminho de leitura
(`record_metric=False`) deixa `agent.db`, `agent.db-wal` e `events.jsonl`
intactos — e que o padrão dos outros chamadores (CLI, Gateway, POST
/api/prepare) continua gravando a métrica.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from agent.adaptive_learning import AdaptiveLearning, SQLiteHistoryBackend
from agent.compiler import TaskContextCompiler
from agent.context_core import ContextPort
from agent.excellence_engine import ExcellenceEngine
from agent.storage import Storage


CONTRACT = (
    "# AOP — Exemplo\n\n"
    "## Contexto\nProjeto temporário para testar leitura sem escrita.\n\n"
    "## Responsabilidades\nAtuar como executor.\n"
    "### Limites\n- Não publicar sem aprovação.\n\n"
    "## Requisitos\n- Rotas de leitura não alteram o banco.\n"
    "### Critérios de aceite\n- Hash do banco igual antes e depois do GET.\n\n"
    "## Supervisão humana (HITL)\n- Aprovação humana antes de publicar.\n"
)

GOAL = "Revisar o contexto do projeto"


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


class GetSemEscritaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        project = self.vault / "02 - Projetos" / "Exemplo"
        project.mkdir(parents=True)
        (project / "AOP.md").write_text(CONTRACT, encoding="utf-8")
        data = self.root / ".ai-agent"
        self.db_path = data / "agent.db"
        self.event_path = data / "events.jsonl"
        # Conexão principal fica aberta, como a do painel: assim o fechamento da
        # conexão de requisição não dispara checkpoint do WAL e o hash do -wal
        # mede só o que a requisição escreveu.
        self.storage = Storage(self.db_path, self.event_path)
        port = ContextPort(self.storage, self.vault)
        port.sync()
        # Aquece o cache de vetores (`vectors`). `HybridRetriever._vector` grava o
        # vetor na primeira leitura de cada entidade: é uma SEGUNDA escrita no
        # caminho GET, fora de compiler/context_core/excellence_engine. Ela está
        # isolada e documentada em `test_busca_com_cache_frio_nao_altera_arquivos`.
        port.search(GOAL, project="Exemplo")

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def _hashes(self) -> dict[str, str | None]:
        return {
            "agent.db": _sha256(self.db_path),
            "agent.db-wal": _sha256(self.db_path.with_name(self.db_path.name + "-wal")),
            "events.jsonl": _sha256(self.event_path),
        }

    def _metric_count(self) -> int:
        return sum(1 for row in self.storage.metrics() if row["name"] == "task_context_tokens")

    def _request_storage(self) -> Storage:
        # Mesmo padrão do do_GET: uma Storage nova por requisição.
        return Storage(self.db_path, self.event_path)

    def _engine(self, request_storage: Storage) -> ExcellenceEngine:
        learning = AdaptiveLearning(SQLiteHistoryBackend(request_storage.db_path))
        return ExcellenceEngine(ContextPort(request_storage, self.vault),
                                learning=learning).enable_integrated_planner()

    # ------------------------------------------------------------ sem métrica
    def test_context_port_compile_sem_metrica_nao_altera_arquivos(self):
        antes, metricas_antes = self._hashes(), self._metric_count()
        request_storage = self._request_storage()
        try:
            package = ContextPort(request_storage, self.vault).compile(
                "Exemplo", GOAL, max_tokens=3000, record_metric=False)
        finally:
            request_storage.close()
        self.assertTrue(package["sections"].get("restricoes"))
        self.assertEqual(self._metric_count(), metricas_antes)
        self.assertEqual(self._hashes(), antes)

    def test_task_context_compiler_sem_metrica_nao_altera_arquivos(self):
        # Caminho de GET /api/compile, que chama o compilador direto.
        from agent.memory import MemoryService
        antes, metricas_antes = self._hashes(), self._metric_count()
        request_storage = self._request_storage()
        try:
            TaskContextCompiler(MemoryService(request_storage, self.vault)).compile(
                "Exemplo", GOAL, "executor", 3000, record_metric=False)
        finally:
            request_storage.close()
        self.assertEqual(self._metric_count(), metricas_antes)
        self.assertEqual(self._hashes(), antes)

    def test_excellence_plan_sem_metrica_nao_altera_arquivos(self):
        antes, metricas_antes = self._hashes(), self._metric_count()
        request_storage = self._request_storage()
        try:
            result = self._engine(request_storage).plan(
                "Exemplo", GOAL, max_tokens=6000, strategy="qualidade_maxima",
                record_metric=False)
        finally:
            request_storage.close()
        self.assertTrue(result.optimization.package["sections"])
        self.assertEqual(self._metric_count(), metricas_antes)
        self.assertEqual(self._hashes(), antes)

    def test_busca_com_cache_frio_nao_altera_arquivos(self):
        """O cache de vetores gravava em leitura; `persist_vectors` desliga isso no caminho sem métrica."""
        with self.storage.connection:
            self.storage.connection.execute("DELETE FROM vectors")
        antes = self._hashes()
        request_storage = self._request_storage()
        try:
            ContextPort(request_storage, self.vault).compile(
                "Exemplo", GOAL, max_tokens=3000, record_metric=False)
        finally:
            request_storage.close()
        self.assertEqual(self._hashes(), antes)

    def test_busca_da_memoria_sem_persistir_nao_altera_arquivos(self):
        with self.storage.connection:
            self.storage.connection.execute("DELETE FROM vectors")
        antes = self._hashes()
        request_storage = self._request_storage()
        try:
            ContextPort(request_storage, self.vault).memory.search("sincronizacao", persist_vectors=False)
        finally:
            request_storage.close()
        self.assertEqual(self._hashes(), antes)

    # ------------------------------------------------------- padrão preservado
    def test_context_port_compile_padrao_continua_gravando_metrica(self):
        antes, metricas_antes = self._hashes(), self._metric_count()
        request_storage = self._request_storage()
        try:
            ContextPort(request_storage, self.vault).compile("Exemplo", GOAL, max_tokens=3000)
        finally:
            request_storage.close()
        self.assertEqual(self._metric_count(), metricas_antes + 1)
        self.assertNotEqual(self._hashes(), antes)

    def test_excellence_plan_padrao_continua_gravando_metrica(self):
        metricas_antes = self._metric_count()
        request_storage = self._request_storage()
        try:
            self._engine(request_storage).plan("Exemplo", GOAL, max_tokens=6000)
        finally:
            request_storage.close()
        self.assertEqual(self._metric_count(), metricas_antes + 1)

    def test_excellence_plan_padrao_nao_exige_parametro_novo_do_contexto(self):
        # Contextos injetados (dublês) que não conhecem `record_metric` seguem
        # funcionando no caminho padrão.
        real = ContextPort(self.storage, self.vault)
        chamadas = []

        class ContextoLegado:
            def compile(self, project, goal, max_tokens=3000):
                chamadas.append(max_tokens)
                return real.compile(project, goal, max_tokens=max_tokens)

        ExcellenceEngine(ContextoLegado()).plan("Exemplo", GOAL, max_tokens=6000)
        self.assertEqual(chamadas, [6000])


if __name__ == "__main__":
    unittest.main()
