from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from .aop import compile_aop_context, sync_aop_vault, validate_aop_file
from .compiler import ContextoObrigatorioNaoCabe
from .context import ContextoObrigatorioNaoCabeLegado
from .context_core import ContextPort
from .adaptive import Evaluator, classify_goal, diagnose, suggest_reformulation
from .gateway import Gateway, default_registry
from .knowledge import KnowledgeIndexer, rag_answer
from .memory import ApprovalRequired, MemoryService
from .context import TokenEstimator
from .runtime import Orchestrator
from .state import StateEngine
from .storage import MigracaoPendente, Storage


def advanced_demo(base: Path | None = None) -> dict:
    from .evaluation import Evaluator
    from .governance import PermissionPolicy
    from .indexing import MultiLanguageIndexer
    from .orchestration import AgentRole, MultiAgentPipeline, PersistentJobQueue, WorkerPool
    from .runtime import MockModel
    root = base or Path(tempfile.mkdtemp(prefix="context-agent-v3-"))
    root.mkdir(parents=True, exist_ok=True)
    sample = root / "Sample.java"; sample.write_text("class Sample { public void run() {} }")
    index = MultiLanguageIndexer().analyze(sample)
    queue = PersistentJobQueue(root / "jobs.db")
    job_id = queue.enqueue("TASK-001", {"request": "Implementar recurso"})
    roles = [AgentRole(name, MockModel(), name) for name in ("planner", "executor", "verifier", "memory_writer")]
    pipeline = MultiAgentPipeline(*roles)
    WorkerPool(queue, lambda payload: pipeline.run(payload["request"], {})).drain()
    PermissionPolicy().authorize("read_file")
    evaluations = Evaluator().suite({"job_completed": lambda: queue.get(job_id)["status"] == "completed", "symbols_found": lambda: len(index["symbols"]) > 0})
    output = {"root": str(root), "index_engine": index["engine"], "symbols": index["symbols"], "job": queue.get(job_id)["status"], "evaluations": evaluations}
    queue.close()
    return output


def demo(base: Path | None = None) -> dict:
    root = base or Path(tempfile.mkdtemp(prefix="context-agent-"))
    storage = Storage(root / "data/agent.db", root / "data/events.jsonl")
    state = StateEngine(storage)
    decision = state.create("decision", "Usar SQLite", "Persistência local simples e verificável", tags=["storage"])
    file_ref = state.create("file", "agent/context.py", "Context Compiler", metadata={"path": "agent/context.py"})
    task = state.create("task", "Compilar contexto mínimo", "Selecionar somente memórias relevantes", scope="agent/context", relations=[decision.id, file_ref.id])
    state.create("fact", "Sem banco vetorial na V1", scope="architecture")
    state.create("bug", "Orçamento pequeno pode omitir fatos", scope="agent/context", relations=[task.id])
    runtime = Orchestrator(storage, Path.cwd())
    result = runtime.run("Implemente a compilação de contexto", task.id, "Economizar tokens", 900)
    state.complete_task(task.id)
    checkpoint = state.checkpoint("Economizar tokens", task.id, "Adicionar provedor real configurável")
    raw = TokenEstimator().estimate([x.to_dict() for x in storage.list()])
    used = result["result"]["context"]["token_estimate"]
    output = {"root": str(root), "raw_tokens": raw, "compiled_tokens": used, "saved_percent": round((1 - used / raw) * 100, 1), "handoff": state.handoff(checkpoint.id), "result": result["result"]["response"]}
    storage.close()
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent")
    parser.add_argument("command", choices=["demo", "demo-advanced", "init", "state", "rebuild", "verify", "analyze", "serve", "mcp-serve", "create", "complete", "aop-validate", "aop-sync", "aop-compile", "backup", "verify-backup", "integrity", "ask", "answer", "providers", "sessions", "evaluate", "feedback", "classify", "index", "rag", "benchmark", "plan", "doctor", "migrate", "release-conversation", "restore", "approve", "reject", "credentials-set", "credentials-delete", "credentials-status", "create-admin", "create-user", "reset-password", "db-migrate", "migrate-to-postgres"])
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--path")
    parser.add_argument("--kind", choices=["task", "decision", "bug", "fact", "file", "checkpoint"])
    parser.add_argument("--title")
    parser.add_argument("--body", default="")
    parser.add_argument("--id")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--goal", default="Retomar o trabalho do projeto")
    parser.add_argument("--max-tokens", type=int, default=3500)
    parser.add_argument("--catalog", type=Path, help="Caminho opcional para o catálogo de modelos (JSON).")
    parser.add_argument("--evidence", help="Id da evidencia que sustenta a conclusao da tarefa (invariante T1).")
    parser.add_argument("--root", action="append", help="Raiz autorizada para indexar. Pode repetir.")
    parser.add_argument("--query", help="Consulta para rag/benchmark.")
    parser.add_argument("--k", type=int, default=5, help="Quantidade de trechos recuperados.")
    parser.add_argument("--verdict", choices=["aprovada", "parcial", "reprovada"], help="Veredito humano da resposta.")
    parser.add_argument("--score", type=int, help="Nota de 1 a 5.")
    parser.add_argument("--provider", help="Provedor do gateway (manual, mock, openai, browser).")
    parser.add_argument("--model", help="Identificador do modelo. Nao ha padrao: e configuracao obrigatoria.")
    parser.add_argument("--role", choices=["planner", "executor", "reviewer", "documenter"], help="Papel vinculado ao servidor MCP (nao e escolhido pelo cliente).")
    parser.add_argument("--email", help="create-admin/create-user/reset-password: email da conta.")
    parser.add_argument("--name", help="create-admin/create-user: nome exibido.")
    parser.add_argument("--org", help="create-admin: nome da organização desta instância.")
    parser.add_argument("--member-role", choices=["owner", "admin", "member", "viewer"], default="member",
                        help="create-user: papel na organização.")
    parser.add_argument("--single-user", action="store_true",
                        help="serve: desliga o login (somente loopback, uso pessoal).")
    parser.add_argument("--dry-run", action="store_true",
                        help="migrate-to-postgres: copia, confere e desfaz (nada fica gravado).")
    parser.add_argument("--public-origin",
                        help="serve: endereço público atrás de proxy no mesmo host (ex.: https://nexus.exemplo.com).")
    parser.add_argument("--min-age-minutes", type=int, default=15,
                        help="release-conversation: idade minima da trava de envio, em minutos.")
    args = parser.parse_args(argv)
    if args.command == "verify-backup":
        if not args.path:
            parser.error("verify-backup exige --path")
        result = MemoryService.verify_backup(args.path)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["ok"] else 2
    if args.command == "aop-validate":
        if not args.path:
            parser.error("aop-validate exige --path")
        result = validate_aop_file(args.path)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["valid"] else 2
    if args.command == "demo":
        print(json.dumps(demo(args.workspace), indent=2, ensure_ascii=False))
        return 0
    if args.command == "demo-advanced":
        print(json.dumps(advanced_demo(args.workspace), indent=2, ensure_ascii=False))
        return 0
    if args.command == "doctor":
        # Somente leitura e antes de qualquer `Storage`: diagnosticar não pode criar banco.
        from .workspace_doctor import diagnose
        origem = "explicito" if args.workspace else "diretorio_atual"
        laudo = diagnose((args.workspace or Path.cwd()), vault=args.vault, port=args.port,
                         workspace_source=origem)
        print(json.dumps(laudo, indent=2, ensure_ascii=False))
        return 2 if laudo["blockers"] else 0
    if args.command == "serve" and args.workspace is None:
        # Sem isto, o painel abria o diretório corrente e criava ali um banco vazio:
        # foi assim que surgiu um segundo banco no checkout de código.
        parser.error("serve exige --workspace explícito (a pasta que contém .ai-agent). "
                     "Use `python -m agent doctor --workspace <pasta> --vault <vault>` para conferir antes.")
    if args.command in ("credentials-set", "credentials-delete", "credentials-status"):
        # Antes de qualquer Storage: credencial não precisa do banco, e nada dela vai para ele.
        if args.workspace is None:
            parser.error(f"{args.command} exige --workspace explícito")
        return _credenciais(args, parser)
    if args.command in ("create-admin", "create-user", "reset-password"):
        if args.workspace is None:
            parser.error(f"{args.command} exige --workspace explícito (a pasta que contém .ai-agent)")
        if not args.email:
            parser.error(f"{args.command} exige --email")
        if args.command != "reset-password" and not args.name:
            parser.error(f"{args.command} exige --name")
        return _contas(args)
    if args.command in ("db-migrate", "migrate-to-postgres"):
        if args.command == "migrate-to-postgres" and args.workspace is None:
            parser.error("migrate-to-postgres exige --workspace explícito (a pasta que contém .ai-agent)")
        return _postgres(args)
    if args.command in ("restore", "approve", "reject"):
        # Comandos humanos que mudam estado: workspace explícito, nunca o diretório corrente.
        if args.workspace is None:
            parser.error(f"{args.command} exige --workspace explícito (a pasta que contém .ai-agent)")
        if args.command == "restore" and not args.path:
            parser.error("restore exige --path com a pasta do backup")
        if args.command in ("approve", "reject") and (not args.id or not (args.body or "").strip()):
            parser.error(f"{args.command} exige --id e --body com o motivo da decisão")
        if args.command == "restore":
            # Backup inválido é recusado antes de abrir o banco vivo: nada é tocado.
            invalido = _backup_invalido(args.path)
            if invalido:
                print(json.dumps(invalido, indent=2, ensure_ascii=False))
                return 2
    root = (args.workspace or Path.cwd()).resolve()
    if args.command == "mcp-serve":
        # B4: mesma regra do painel. Sem --workspace explícito não abre banco
        # (nem do diretório corrente, nem de CONTEXTFORGE_WORKSPACE); vault só por
        # --vault ou contextforge.json do workspace. Erros vão para stderr porque
        # stdout é o canal JSON-RPC do cliente MCP.
        import sys
        from .mcp_server import serve as serve_mcp
        from .memory import WorkspaceInvalido
        if args.workspace is None:
            parser.error("mcp-serve exige --workspace explícito (a pasta que contém .ai-agent). "
                         "Use `python -m agent doctor --workspace <pasta> --vault <vault>` para conferir antes.")
        try:
            serve_mcp(args.workspace, role=args.role, vault=args.vault)
        except WorkspaceInvalido as erro:
            print(json.dumps({"erro": "WorkspaceInvalido", "mensagem": str(erro)}, ensure_ascii=False), file=sys.stderr)
            return 2
        except MigracaoPendente as erro:
            print(json.dumps({"erro": "MigracaoPendente", "mensagem": str(erro), "banco": str(erro.db_path),
                              "versao_atual": erro.versao_atual, "pendentes": erro.pendentes,
                              "acao": f"python -m agent migrate --workspace {root}"},
                             ensure_ascii=False), file=sys.stderr)
            return 5
        return 0
    data = root / ".ai-agent"
    try:
        # Banco com dados nunca é migrado ao abrir: só pelo comando `migrate`, com backup.
        if os.environ.get("NEXUS_DATABASE_URL") and args.command != "migrate":
            from .storage import open_storage
            storage = open_storage(data)
        else:
            storage = Storage(data / "agent.db", data / "events.jsonl", apply_migrations=False,
                              defer_migrations=args.command == "migrate")
    except MigracaoPendente as erro:
        print(json.dumps({"erro": "MigracaoPendente", "mensagem": str(erro), "banco": str(erro.db_path),
                          "versao_atual": erro.versao_atual, "pendentes": erro.pendentes,
                          "acao": f"python -m agent migrate --workspace {root}"},
                         indent=2, ensure_ascii=False))
        return 5
    try:
        return _dispatch(args, parser, root, storage)
    except (ContextoObrigatorioNaoCabe, ContextoObrigatorioNaoCabeLegado) as erro:
        # A secao 3.12 manda avisar e oferecer saida, nao despejar traceback.
        print(json.dumps({"erro": type(erro).__name__, "mensagem": str(erro),
                          "faltam": getattr(erro, "faltam", None),
                          "necessario": getattr(erro, "necessario", None),
                          "max_tokens": getattr(erro, "max_tokens", None),
                          "saidas": getattr(erro, "saidas", [])},
                         indent=2, ensure_ascii=False))
        return 3
    finally:
        storage.close()


def _dispatch(args, parser, root, storage) -> int:
    if args.command == "aop-sync":
        if not args.vault:
            parser.error("aop-sync exige --vault")
        print(json.dumps(sync_aop_vault(args.vault, storage), indent=2, ensure_ascii=False))
    elif args.command == "aop-compile":
        if not args.project:
            parser.error("aop-compile exige --project")
        print(json.dumps(compile_aop_context(args.project, args.goal, storage, args.max_tokens), indent=2, ensure_ascii=False))
    elif args.command == "plan":
        if not args.project:
            parser.error("plan exige --project")
        from .excellence_engine import ExcellenceEngine
        core = ContextPort(storage, args.vault)
        engine = ExcellenceEngine(core, catalog_path=args.catalog) if args.catalog else ExcellenceEngine(core)
        engine.enable_integrated_planner()
        resultado = engine.plan(args.project, args.goal, max_tokens=args.max_tokens)
        print(json.dumps(resultado.to_dict(), indent=2, ensure_ascii=False))
    elif args.command == "providers":
        # Limitações e permissões visíveis: critério de saída da Fase 3.
        gateway = Gateway(ContextPort(storage, args.vault), default_registry(credential_store=_credential_store(root)))
        print(json.dumps(gateway.status(), indent=2, ensure_ascii=False))
    elif args.command == "sessions":
        gateway = Gateway(ContextPort(storage, args.vault), default_registry(credential_store=_credential_store(root)))
        print(json.dumps(gateway.history(args.project), indent=2, ensure_ascii=False))
    elif args.command == "ask":
        if not args.project:
            parser.error("ask exige --project")
        gateway = Gateway(ContextPort(storage, args.vault), default_registry(credential_store=_credential_store(root)))
        provider = args.provider or "manual"
        if provider == "manual":
            prepared = gateway.prepare(args.project, args.goal, max_tokens=args.max_tokens, provider=provider)
            destino = Path(args.path) if args.path else root / ".ai-agent" / "prompts" / f"{prepared['session']}.md"
            gateway.write_prompt(prepared, destino)
            print(json.dumps({"session": prepared["session"], "project": prepared["project"],
                              "prompt_file": str(destino), "token_estimate": prepared["token_estimate"],
                              "omitido": len(prepared["omitted"]),
                              "classificacao": classify_goal(args.goal).to_dict(),
                              "proximo_passo": f"Cole o conteúdo no provedor que preferir e registre a resposta com: "
                                               f"python -m agent answer --id {prepared['session']} --path <arquivo>"},
                             indent=2, ensure_ascii=False))
        else:
            # Envio automático: pode gerar custo, conforme o provedor.
            resultado = gateway.send(provider, args.project, args.goal, max_tokens=args.max_tokens)
            print(json.dumps(resultado, indent=2, ensure_ascii=False))
    elif args.command == "answer":
        if not args.id or not args.path:
            parser.error("answer exige --id e --path")
        core = ContextPort(storage, args.vault)
        gateway = Gateway(core, default_registry(credential_store=_credential_store(root)))
        texto = Path(args.path).read_text(encoding="utf-8")
        registro = gateway.complete(args.id, texto, args.provider or "manual", args.model)
        # Diagnóstico automático: aponta o que falta, não reescreve a resposta.
        sessao = core.memory.state.require(args.id, "session")
        objetivo = sessao.body
        pacote = core.compile(sessao.metadata["aop_project"], objetivo,
                              max_tokens=sessao.metadata.get("max_tokens", 3000))
        laudo = diagnose(texto, pacote, objetivo)
        saida = {**registro, "diagnostico": laudo}
        if not laudo["ok"]:
            saida["reformulacao"] = suggest_reformulation(objetivo, laudo, pacote)
        saida["proximo_passo"] = (f"Avalie a resposta: python -m agent evaluate --id {args.id} "
                                  f"--verdict aprovada|parcial|reprovada [--score 1-5] [--body \"nota\"]")
        print(json.dumps(saida, indent=2, ensure_ascii=False))
    elif args.command == "index":
        if not args.root:
            parser.error("index exige ao menos um --root (autorizacao explicita da fonte)")
        core = ContextPort(storage, args.vault)
        print(json.dumps(KnowledgeIndexer(core, args.root).index(args.project), indent=2, ensure_ascii=False))
    elif args.command == "rag":
        if not args.query:
            parser.error("rag exige --query")
        core = ContextPort(storage, args.vault)
        print(json.dumps(rag_answer(core, args.query, args.project, k=args.k), indent=2, ensure_ascii=False))
    elif args.command == "benchmark":
        if not args.path:
            parser.error("benchmark exige --path para o conjunto de consultas (JSON)")
        from .benchmark import compare, load_queryset, run as run_benchmark
        core = ContextPort(storage, args.vault)
        consultas = load_queryset(args.path)
        hibrido = run_benchmark(
            lambda q: [h["id"] for h in core.memory.search(q.query, project=q.project, limit=args.k)],
            consultas, k=args.k, label="hibrido (atual)")
        lexical = run_benchmark(
            lambda q: [i for i, _ in storage.fts(" OR ".join(q.query.split()), limit=args.k)],
            consultas, k=args.k, label="somente lexical (BM25)")
        print(json.dumps({"relatorios": [hibrido, lexical],
                          "comparacao": compare([hibrido, lexical], k=args.k)}, indent=2, ensure_ascii=False))
    elif args.command == "classify":
        print(json.dumps(classify_goal(args.goal).to_dict(), indent=2, ensure_ascii=False))
    elif args.command == "evaluate":
        if not args.id or not args.verdict:
            parser.error("evaluate exige --id e --verdict")
        core = ContextPort(storage, args.vault)
        print(json.dumps(Evaluator(core).evaluate(args.id, args.verdict, args.score, args.body, human=True),
                         indent=2, ensure_ascii=False))
    elif args.command == "feedback":
        core = ContextPort(storage, args.vault)
        avaliador = Evaluator(core)
        print(json.dumps({"resumo": avaliador.summary(args.project),
                          "avaliacoes": avaliador.feedback(args.project)}, indent=2, ensure_ascii=False))
    elif args.command == "init":
        state = StateEngine(storage)
        task = state.create("task", "Definir primeira tarefa", status="open") if not storage.list("task") else storage.list("task")[-1]
        print(json.dumps({"workspace": str(root), "task": task.to_dict()}, indent=2, ensure_ascii=False))
    elif args.command == "state":
        print(json.dumps([entity.to_dict() for entity in storage.list()], indent=2, ensure_ascii=False))
    elif args.command == "rebuild":
        print(json.dumps({"rebuilt_entities": storage.rebuild_database()}))
    elif args.command == "backup":
        # Backup com manifest, gerado pelo próprio produto, para que
        # verify-backup e restore consigam validá-lo depois (R6).
        destination = Path(args.path) if args.path else root / ".ai-agent" / "backups"
        core = ContextPort(storage, args.vault)
        print(json.dumps(core.backup(destination, include_vault=bool(args.vault)), indent=2, ensure_ascii=False))
    elif args.command == "integrity":
        print(json.dumps(storage.integrity(), indent=2, ensure_ascii=False))
    elif args.command == "verify":
        from .verifier import DeterministicVerifier
        result = DeterministicVerifier(root).run(["python", "-m", "unittest", "discover", "-s", "tests", "-v"])
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    elif args.command == "analyze":
        from .analyzer import PythonAnalyzer
        if not args.path:
            parser.error("analyze exige --path")
        print(json.dumps(PythonAnalyzer().analyze(root / args.path), indent=2, ensure_ascii=False))
    elif args.command == "create":
        if not args.kind or not args.title:
            parser.error("create exige --kind e --title")
        print(json.dumps(StateEngine(storage).create(args.kind, args.title, args.body).to_dict(), indent=2, ensure_ascii=False))
    elif args.command == "complete":
        if not args.id:
            parser.error("complete exige --id")
        if not args.evidence:
            # A invariante T1 diz que nenhuma tarefa é concluída sem evidência.
            # MemoryService já exigia; esta rota usava StateEngine e contornava.
            parser.error("complete exige --evidence com o id de uma evidência registrada (invariante T1). "
                         "Registre com `record_evidence` antes de concluir.")
        core = ContextPort(storage, args.vault)
        print(json.dumps(core.memory.complete_task(args.id, agent="cli-local",
                                                   role=args.role or "executor",
                                                   evidence_id=args.evidence),
                         indent=2, ensure_ascii=False))
    elif args.command == "serve":
        from .dashboard import serve
        try:
            serve(storage, port=args.port, vault=args.vault, auth=not args.single_user,
                  public_origin=args.public_origin)
        except OSError as erro:
            print(json.dumps({"erro": "PortaEmUso",
                              "mensagem": f"A porta {args.port} já está em uso ou indisponível ({erro}). "
                                          "Outro servidor NEXUS pode estar ativo: identifique-o antes de iniciar outro.",
                              "porta": args.port}, indent=2, ensure_ascii=False))
            return 4
    elif args.command == "migrate":
        return _migrate(storage, root / ".ai-agent")
    elif args.command == "restore":
        return _restore(args, root, storage)
    elif args.command in ("approve", "reject"):
        return _decidir_aprovacao(args, root, storage, aprovado=args.command == "approve")
    elif args.command == "release-conversation":
        if not args.id or not (args.body or "").strip():
            parser.error("release-conversation exige --id e --body com o que foi conferido no provedor")
        from datetime import timedelta
        gateway = Gateway(ContextPort(storage, args.vault), default_registry(credential_store=_credential_store(root)))
        try:
            resultado = gateway.release_interrupted_conversation(
                args.id, args.body, human=True, min_age=timedelta(minutes=max(0, args.min_age_minutes)))
        except (KeyError, ValueError) as erro:
            print(json.dumps({"erro": type(erro).__name__, "mensagem": str(erro)}, indent=2, ensure_ascii=False))
            return 2
        print(json.dumps(resultado, indent=2, ensure_ascii=False))
    return 0


def _migrate(storage: Storage, data: Path) -> int:
    """Backup verificado primeiro; migração depois; reabertura normal no fim."""
    from .migrations import migrate as aplicar
    pendentes = list(getattr(storage, "pending_migrations", []))
    if not pendentes:
        print(json.dumps({"aplicadas": [], "mensagem": "Nenhuma migração pendente."}, indent=2, ensure_ascii=False))
        return 0
    backup = MemoryService(storage).backup(data / "backups", include_vault=False, label="pre-migracao")
    verificacao = MemoryService.verify_backup(backup["path"])
    if not verificacao["ok"]:
        print(json.dumps({"erro": "BackupInvalido", "mensagem": "O backup não passou na verificação; nada foi migrado.",
                          "backup": backup["path"], "verificacao": verificacao}, indent=2, ensure_ascii=False))
        return 2
    aplicadas = aplicar(storage.connection)
    storage.close()
    Storage(data / "agent.db", data / "events.jsonl").close()  # reabre normalmente: esquema e índice
    print(json.dumps({"aplicadas": aplicadas, "pendentes_antes": pendentes,
                      "backup": {"path": backup["path"], "ok": True, "entities": verificacao["entities"]}},
                     indent=2, ensure_ascii=False))
    return 0


def _backup_invalido(path: str) -> dict | None:
    """Verifica o backup sem tocar no banco vivo. `None` quando ele pode ser restaurado.

    Confere a presença dos arquivos antes de `verify_backup`, porque ele abre
    `agent.db` com `sqlite3.connect`, que criaria um arquivo vazio na pasta do backup.
    """
    pasta = Path(path).resolve()
    base = {"erro": "BackupInvalido", "restaurado": False, "backup": str(pasta)}
    faltando = [nome for nome in ("manifest.json", "agent.db") if not (pasta / nome).is_file()]
    if not pasta.is_dir() or faltando:
        return {**base, "faltando": faltando,
                "mensagem": "A pasta não é um backup do NEXUS (faltam manifest.json ou agent.db). Nada foi alterado."}
    try:
        verificacao = MemoryService.verify_backup(pasta)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as erro:
        return {**base, "mensagem": f"Não foi possível verificar o backup ({type(erro).__name__}: {erro}). "
                                    "Nada foi alterado."}
    if not verificacao["ok"]:
        return {**base, "verificacao": verificacao,
                "mensagem": "O backup não passou na verificação (hash ou integridade). Nada foi alterado."}
    return None


def _restore(args, root: Path, storage: Storage) -> int:
    """Restaura só com aprovação humana registrada; sem ela, devolve o pedido pendente.

    `MemoryService.restore` fecha `storage`; o `finally` de `main` tolera isso
    porque `Storage.close` é idempotente.
    """
    backup = Path(args.path).resolve()  # alvo canônico: a aprovação vale para este caminho exato
    try:
        resultado = MemoryService(storage, vault=args.vault).restore(backup, root, human=True)
    except ApprovalRequired as pedido:
        aprovacao = pedido.approval
        print(json.dumps({
            "erro": "AprovacaoNecessaria", "restaurado": False,
            "mensagem": "Restaurar substitui o banco vivo e exige aprovação humana. O banco não foi alterado; "
                        "o pedido de aprovação ficou registrado.",
            "aprovacao": {"id": aprovacao.id, "status": aprovacao.status,
                          "action": aprovacao.metadata.get("action"), "target": str(backup)},
            "acao": f'python -m agent approve --workspace "{root}" --id {aprovacao.id} --body "<motivo>"',
            "recusar": f'python -m agent reject --workspace "{root}" --id {aprovacao.id} --body "<motivo>"',
            "depois": f'python -m agent restore --workspace "{root}" --path "{backup}"',
        }, indent=2, ensure_ascii=False))
        return 2
    except ValueError as erro:  # verificação repetida dentro de restore, antes de qualquer cópia
        print(json.dumps({"erro": "BackupInvalido", "restaurado": False, "backup": str(backup),
                          "mensagem": str(erro)}, indent=2, ensure_ascii=False))
        return 2
    print(json.dumps({"restaurado": True, **resultado}, indent=2, ensure_ascii=False))
    return 0


def _decidir_aprovacao(args, root: Path, storage: Storage, aprovado: bool) -> int:
    """`approve`/`reject`: o humano decide pela CLI local, com motivo registrado."""
    memory = MemoryService(storage, vault=args.vault)
    try:
        resultado = memory.decide_approval(args.id, aprovado, "human-cli", args.body.strip(), human=True)
    except (KeyError, ValueError) as erro:
        print(json.dumps({"erro": type(erro).__name__, "id": args.id,
                          "mensagem": f"Aprovação inexistente ou já decidida: {erro}"}, indent=2, ensure_ascii=False))
        return 2
    entidade = storage.get(args.id)
    saida = {**resultado, "action": entidade.metadata.get("action"), "target": entidade.metadata.get("target"),
             "approved_for_agent": entidade.metadata.get("approved_for_agent"),
             "decided_by": "human-cli", "motivo": args.body.strip()}
    if aprovado and saida["action"] == "restore_backup":
        saida["proximo_passo"] = (f'Rode de novo: python -m agent restore --workspace "{root}" '
                                  f'--path "<a mesma pasta de backup>"')
    print(json.dumps(saida, indent=2, ensure_ascii=False))
    return 0


def _ler_senha() -> str:
    """Senha por `getpass` (duas vezes) ou NEXUS_ADMIN_PASSWORD para automação; nunca por argumento."""
    import getpass
    import os
    import sys
    if os.environ.get("NEXUS_ADMIN_PASSWORD"):
        return os.environ["NEXUS_ADMIN_PASSWORD"]
    if not sys.stdin.isatty():
        raise ValueError("Sem terminal interativo: defina NEXUS_ADMIN_PASSWORD para uso automatizado.")
    primeira = getpass.getpass("Senha (mínimo 12 caracteres): ")
    if getpass.getpass("Repita a senha: ") != primeira:
        raise ValueError("As senhas não conferem.")
    return primeira


def _contas(args) -> int:
    from .auth import AuthError
    from .auth_runtime import build_auth_service
    auth = build_auth_service(Path(args.workspace).resolve() / ".ai-agent")
    try:
        senha = _ler_senha()
        if args.command == "create-admin":
            result = auth.bootstrap_owner(args.email, senha, display_name=args.name,
                                          organization_name=args.org)
        elif args.command == "create-user":
            result = auth.add_member(auth.operator_principal(), args.email, senha,
                                     display_name=args.name, role=args.member_role)
        else:
            result = auth.admin_set_password(args.email, senha)
        print(json.dumps({"ok": True, "status": result["status"], "email": args.email,
                          "role": result.get("role")}, indent=2, ensure_ascii=False))
        return 0
    except (AuthError, ValueError) as erro:
        print(json.dumps({"ok": False, "erro": str(erro)}, indent=2, ensure_ascii=False))
        return 2
    finally:
        auth.close()


def _credenciais(args, parser) -> int:
    """Credenciais BYOK no armazenamento protegido do SO (DPAPI no Windows).

    A chave só entra por `getpass`, num terminal interativo: nunca por argumento
    (fica no histórico do shell e na lista de processos) nem por pipe. Nenhuma
    saída contém o valor; nada é registrado no banco nem no event log.
    """
    import getpass
    import sys
    from .credentials import PROVIDERS, CredentialError, CredentialStore

    store = CredentialStore(Path(args.workspace).resolve() / ".ai-agent" / "credentials")
    if args.command == "credentials-status":
        print(json.dumps({"credenciais": {p: ("configurada" if tem else "ausente") for p, tem in store.status().items()},
                          "nota": "a variável de ambiente do provedor, se definida, tem precedência; valores nunca são exibidos"},
                         indent=2, ensure_ascii=False))
        return 0
    if args.provider not in PROVIDERS:
        parser.error(f"--provider deve ser um de: {', '.join(PROVIDERS)}")
    try:
        if args.command == "credentials-delete":
            if not store.has(args.provider):
                print(json.dumps({"provider": args.provider, "removida": False, "mensagem": "Não havia credencial gravada."},
                                 indent=2, ensure_ascii=False))
                return 0
            if input(f"Remover a credencial de {args.provider}? [s/N] ").strip().lower() != "s":
                print(json.dumps({"provider": args.provider, "removida": False, "mensagem": "Cancelado."}, ensure_ascii=False))
                return 2
            store.delete(args.provider)
            print(json.dumps({"provider": args.provider, "removida": True}, indent=2, ensure_ascii=False))
            return 0
        if not sys.stdin.isatty():
            print(json.dumps({"erro": "TerminalNecessario",
                              "mensagem": "credentials-set exige terminal interativo: a chave não é aceita por pipe nem por argumento."},
                             ensure_ascii=False))
            return 2
        primeira = getpass.getpass("Chave de API (não será exibida): ")
        segunda = getpass.getpass("Repita a chave: ")
        if primeira != segunda:
            print(json.dumps({"erro": "ChavesDiferentes", "mensagem": "As duas digitações não conferem. Nada foi gravado."},
                             ensure_ascii=False))
            return 2
        store.set(args.provider, primeira)
        del primeira, segunda
    except CredentialError as erro:
        print(json.dumps({"erro": type(erro).__name__, "mensagem": str(erro)}, ensure_ascii=False))
        return 2
    print(json.dumps({"provider": args.provider, "gravada": True, "armazenamento": "protegido pelo sistema (DPAPI)",
                      "nota": f"o modelo continua vindo de {args.provider.upper()}_MODEL; nada foi ativado automaticamente"},
                     indent=2, ensure_ascii=False))
    return 0


def _credential_store(root: Path):
    """Armazenamento protegido do workspace; consultado só sem a variável de ambiente."""
    from .credentials import CredentialStore
    return CredentialStore(Path(root) / ".ai-agent" / "credentials")


def _postgres(args) -> int:
    """db-migrate: aplica o schema como dono. migrate-to-postgres: copia o SQLite com conferência."""
    owner_url = os.environ.get("NEXUS_DATABASE_OWNER_URL")
    app_url = os.environ.get("NEXUS_DATABASE_URL")
    try:
        if args.command == "db-migrate":
            if not owner_url:
                print(json.dumps({"ok": False, "erro": "Defina NEXUS_DATABASE_OWNER_URL (papel dono do schema)."},
                                 ensure_ascii=False), file=sys.stderr)
                return 2
            from .pg_storage import apply_schema
            print(json.dumps({"ok": True, "schema_version": apply_schema(owner_url)}))
            return 0
        if not app_url:
            print(json.dumps({"ok": False, "erro": "Defina NEXUS_DATABASE_URL (papel da aplicação)."},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        data = args.workspace.resolve() / ".ai-agent"
        from .auth_runtime import build_auth_service
        auth = build_auth_service(data)
        try:
            org = os.environ.get("NEXUS_ORG_ID") or auth.instance_org_id()
        finally:
            auth.close()
        if not org:
            print(json.dumps({"ok": False, "erro": "Crie o dono antes (create-admin): a organização vem dele."},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        from .pg_migrate import migrate_sqlite_to_postgres
        relatorio = migrate_sqlite_to_postgres(data, app_url, org, dry_run=args.dry_run)
        print(json.dumps(relatorio, indent=2, ensure_ascii=False))
        return 0 if relatorio["ok"] else 1
    except Exception as erro:  # driver ausente, conexão recusada, permissão
        print(json.dumps({"ok": False, "erro": type(erro).__name__, "mensagem": str(erro)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
