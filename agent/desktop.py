"""Aplicativo de desktop do NEXUS Pessoal.

Sobe o painel local (servidor HTTP em `127.0.0.1`, porta efêmera atribuída pelo
sistema operacional) numa thread em segundo plano e abre uma janela nativa com o
`pywebview`. Sem nuvem e sem porta exposta na rede.

Modelo de segurança: por padrão o aplicativo é de uso pessoal e não pede login.
Todo POST continua exigindo cliente loopback, Host e Origin conhecidos e o token
CSRF da página; o GET confere o Host (bloqueia DNS rebinding). Em computador
compartilhado por várias contas, use ``NEXUS_DESKTOP_AUTH=1`` para exigir login.

Empacotado com PyInstaller, vira um executável de duplo clique para Windows,
macOS e Linux. Veja `scripts/build_app.py`.

Propriedade de Gabriel Arcanjo. Uso regido pelo arquivo LICENSE.
"""
from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__

APP_NAME = "NEXUS Pessoal"
LICENSE_NOTICE = (
    f"NEXUS Pessoal {__version__} — software proprietário.\n"
    "Copyright (c) 2026 Gabriel Arcanjo. Todos os direitos reservados.\n"
    "Uso regido pelo arquivo LICENSE. Proibido copiar, modificar ou distribuir "
    "sem autorização por escrito.\n"
)


class MigracaoRecusada(RuntimeError):
    """O backup anterior à migração não passou na verificação; nada foi migrado."""


def default_home() -> Path:
    """Pasta durável de dados do usuário (fora do pacote da aplicação)."""
    override = os.environ.get("NEXUS_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".nexus-pessoal").resolve()


def prepare_home(home: Path) -> Path:
    """Cria a pasta de dados acessível só pelo dono (POSIX) e devolve `.ai-agent`."""
    home.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(home, 0o700)
    data = home / ".ai-agent"
    data.mkdir(exist_ok=True)
    return data


def open_storage(data: Path):
    """Abre o banco. Migração pendente só roda depois de um backup verificado.

    Mesma regra do comando `migrate` da CLI: banco com dados nunca é migrado ao
    abrir sem cópia de segurança. Banco novo é criado e migrado normalmente.
    """
    from .memory import MemoryService
    from .migrations import migrate
    from .storage import MigracaoPendente, Storage

    db, events = data / "agent.db", data / "events.jsonl"
    try:
        return Storage(db, events, apply_migrations=False)
    except MigracaoPendente:
        pass
    storage = Storage(db, events, apply_migrations=False, defer_migrations=True)
    try:
        backup = MemoryService(storage).backup(data / "backups", include_vault=False, label="pre-migracao")
        if not MemoryService.verify_backup(backup["path"])["ok"]:
            raise MigracaoRecusada(f"Backup em {backup['path']} não passou na verificação; nada foi migrado.")
        migrate(storage.connection)
    finally:
        storage.close()
    return Storage(db, events, apply_migrations=False)


def build_server(storage, data: Path):
    """Monta o servidor HTTP local numa porta efêmera. Devolve (servidor, url)."""
    from .caderno_web import handler
    from .dashboard import ExclusiveHTTPServer

    auth_service = None
    if os.environ.get("NEXUS_DESKTOP_AUTH") == "1":
        from .auth_runtime import build_auth_service
        from .dashboard import handler  # com login, só o painel completo: o caderno é de uma pessoa
        auth_service = build_auth_service(data, secure_cookie=False)

    server = ExclusiveHTTPServer(
        ("127.0.0.1", 0),  # porta 0 = o sistema operacional escolhe uma porta livre
        handler(storage, None, auth_service=auth_service, public_origin=None),
    )
    return server, f"http://127.0.0.1:{server.server_port}/"


def _ensure_streams(home: Path) -> None:
    """No executável sem console (Windows/macOS) stdout/stderr são None: grava em log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = open(home / "nexus.log", "a", encoding="utf-8", buffering=1)  # vive até o fim do processo
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def _open_native_window(url: str) -> bool:
    """Abre a janela nativa. Devolve False se não houver backend gráfico disponível."""
    try:
        import webview  # pywebview
    except ImportError:
        return False
    try:
        webview.create_window(APP_NAME, url, width=1180, height=800, min_size=(900, 640))
        if hasattr(webview, "settings"):
            webview.settings["ALLOW_DOWNLOADS"] = True  # "Baixar o projeto em texto"
        # No Linux o pacote traz Qt; sem isto o pywebview tentaria GTK antes.
        webview.start(**({"gui": "qt"} if sys.platform.startswith("linux") else {}))
    except Exception as erro:  # backend gráfico ausente (ex.: Linux sem Qt/GTK)
        print(f"Janela nativa indisponível ({erro}).", file=sys.stderr, flush=True)
        return False
    return True


def run() -> int:
    """Ponto de entrada do aplicativo de desktop."""
    home = default_home()
    data = prepare_home(home)
    _ensure_streams(home)
    print(LICENSE_NOTICE, file=sys.stderr, flush=True)

    storage = open_storage(data)
    server, url = build_server(storage, data)
    thread = threading.Thread(target=server.serve_forever, name="nexus-http", daemon=True)
    thread.start()
    print(f"{APP_NAME}: {url}  (dados em {home})", file=sys.stderr, flush=True)

    try:
        if not _open_native_window(url):
            print("Abrindo no navegador padrão. Encerre com Ctrl+C.", file=sys.stderr, flush=True)
            webbrowser.open(url)
            try:
                thread.join()
            except KeyboardInterrupt:
                pass
    finally:
        server.shutdown()
        server.server_close()
        storage.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
