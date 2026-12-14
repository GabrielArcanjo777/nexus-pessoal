"""Montagem do AuthService para o painel em execução real.

Numa instância auto-hospedada não há servidor de email configurado. Tokens de
uso único (redefinição de senha, verificação) vão para uma caixa de saída local,
com permissão 0600, que só quem opera a máquina lê. Nada disso aparece em resposta
HTTP: o modo `development` (que devolve o token no JSON) fica desligado.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

from .auth import AuthService

AUTH_DB_NAME = "auth.db"
OUTBOX_DIR = "outbox"
_PURPOSES = {"verify_email", "password_reset"}


class LocalOutbox:
    """Entrega de tokens por arquivo local protegido (canal fora de banda)."""

    def __init__(self, directory: str | os.PathLike[str]):
        self.directory = Path(directory)

    def __call__(self, purpose: str, recipient_email: str, token: str) -> None:
        if purpose not in _PURPOSES:
            raise ValueError(f"Propósito de entrega desconhecido: {purpose!r}")
        self.directory.mkdir(parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        name = f"{int(time.time())}-{purpose}-{secrets.token_hex(4)}.json"
        path = self.directory / name
        payload = json.dumps({"purpose": purpose, "email": recipient_email, "token": token,
                              "created_at": int(time.time())}, ensure_ascii=False)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)


def build_auth_service(data_dir: str | os.PathLike[str], *, secure_cookie: bool = False) -> AuthService:
    """AuthService de produção: cadastro fechado; `secure_cookie=True` quando servido em HTTPS."""
    data_dir = Path(data_dir)
    return AuthService(
        data_dir / AUTH_DB_NAME,
        development=False,
        delivery=LocalOutbox(data_dir / OUTBOX_DIR),
        open_registration=False,
        secure_cookie=secure_cookie,
    )


__all__ = ["AUTH_DB_NAME", "LocalOutbox", "build_auth_service"]
