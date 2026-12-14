"""Central de Integrações do NEXUS — camada compartilhada por todos os módulos.

Responsabilidades
-----------------
1. Catalogar integrações disponíveis (manifesto: categoria, provedor, método de
   autenticação, permissões, capacidades, operações de leitura e escrita).
2. Guardar credenciais cifradas em repouso, com a chave mestra fora do código e
   fora do banco (`NEXUS_VAULT_KEY` ou arquivo de chave 0600).
3. Controlar estado da conexão, autorização, teste, revogação e rotação.
4. Executar operações de leitura livremente e de escrita somente com aprovação
   humana explícita, restritas por grants de projeto/agente.
5. Registrar uso, falhas, limites e auditoria sem jamais gravar o segredo.
6. Alimentar o orquestrador com as integrações realmente prontas.

O que este módulo nunca faz
---------------------------
- Não inventa credenciais nem declara conexão não testada.
- Não sincroniza ChatGPT/Claude: só importação manual de exportação autorizada.
- Não devolve segredo algum em `to_dict`, log, evento ou mensagem de erro.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable

from .integration_connectors import (
    BaseConnector,
    ConnectorError,
    ConnectorManifest,
    HttpTransport,
    default_connectors,
)
from .models import Entity

# --------------------------------------------------------------------------- estados


class IntegrationState(str, Enum):
    DESCONECTADA = "disconnected"
    AGUARDANDO_AUTORIZACAO = "pending_authorization"
    CONECTADA = "connected"
    FUNCIONANDO = "healthy"
    COM_ERRO = "error"
    CREDENCIAL_EXPIRADA = "credential_expired"
    CONFIGURACAO_INCOMPLETA = "incomplete_configuration"


STATE_LABELS: dict[IntegrationState, str] = {
    IntegrationState.DESCONECTADA: "Desconectada",
    IntegrationState.AGUARDANDO_AUTORIZACAO: "Aguardando autorização",
    IntegrationState.CONECTADA: "Conectada",
    IntegrationState.FUNCIONANDO: "Funcionando",
    IntegrationState.COM_ERRO: "Com erro",
    IntegrationState.CREDENCIAL_EXPIRADA: "Credencial expirada",
    IntegrationState.CONFIGURACAO_INCOMPLETA: "Configuração incompleta",
}

#: Estados em que a integração pode ser usada pelo orquestrador.
USABLE_STATES = frozenset({
    IntegrationState.CONECTADA.value,
    IntegrationState.FUNCIONANDO.value,
})


class IntegrationError(Exception):
    """Falha de integração com `kind` estável para a interface e a auditoria."""

    def __init__(self, message: str, *, kind: str = "integration_error", status: int = 400):
        super().__init__(message)
        self.kind = kind
        self.status = status


class VaultUnavailable(IntegrationError):
    """Não há cofre utilizável: o segredo não é gravado em lugar nenhum."""


# --------------------------------------------------------------------------- cofre


def _coerce_key(raw: str) -> bytes:
    """Aceita chave Fernet (base64url de 32 bytes) ou 32 bytes em hex."""
    text = (raw or "").strip()
    if not text:
        raise VaultUnavailable("Chave mestra vazia.", kind="vault_unavailable")
    for decoder in (
        lambda value: base64.urlsafe_b64decode(value.encode("ascii")),
        lambda value: bytes.fromhex(value),
    ):
        try:
            material = decoder(text)
        except Exception:
            continue
        if len(material) == 32:
            return base64.urlsafe_b64encode(material)
    raise VaultUnavailable(
        "Chave mestra inválida: use 32 bytes em hexadecimal ou uma chave Fernet base64url.",
        kind="vault_unavailable",
    )


class SecretVault:
    """Cofre de credenciais cifrado em repouso (Fernet / AES-128-CBC+HMAC).

    Ordem de resolução da chave mestra:
    1. variável de ambiente `NEXUS_VAULT_KEY`;
    2. arquivo `<diretório>/integrations.key` com permissão 0600.

    A chave nunca é escrita no banco, nos eventos nem em código. Se nenhuma das
    duas fontes existir, o cofre é criado uma vez com permissão restrita; se o
    arquivo não puder ser protegido, o cofre recusa em vez de gravar em claro.
    """

    ENV_KEY = "NEXUS_VAULT_KEY"
    FILE_NAME = "integrations.key"

    def __init__(self, directory: str | Path, *, environ: dict[str, str] | None = None):
        self.directory = Path(directory)
        self.environ = dict(os.environ) if environ is None else dict(environ)
        self._cache: bytes | None = None
        self._source: str | None = None

    # -- chave ------------------------------------------------------------
    @property
    def key_source(self) -> str | None:
        try:
            self._load()
        except VaultUnavailable:
            return None
        return self._source

    def _load(self) -> bytes:
        if self._cache is not None:
            return self._cache
        raw = self.environ.get(self.ENV_KEY)
        if raw:
            key = _coerce_key(raw)
            self._cache, self._source = key, "environment"
            return key
        path = self.directory / self.FILE_NAME
        if path.is_file():
            material = path.read_bytes()
            if path.stat().st_mode & 0o077:
                # O arquivo é legível por outros usuários: não o usamos.
                raise VaultUnavailable(
                    f"Arquivo de chave mestra {path.name} tem permissão ampla; "
                    "corrija para 0600 antes de usar a Central.",
                    kind="vault_unavailable",
                )
            key = _coerce_key(material.decode("utf-8", "replace"))
            self._cache, self._source = key, "keyfile"
            return key
        key = base64.urlsafe_b64encode(os.urandom(32))
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(key)
        except FileExistsError:
            return self._load()
        except OSError as error:
            raise VaultUnavailable(
                f"Não foi possível criar a chave mestra em {self.directory}: {error.strerror}.",
                kind="vault_unavailable",
            ) from None
        os.chmod(path, 0o600)
        self._cache, self._source = key, "generated_keyfile"
        return key

    def _fernet(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError as error:  # pragma: no cover - dependência declarada no ambiente
            raise VaultUnavailable(
                "A biblioteca `cryptography` não está instalada; o cofre recusa gravar em claro.",
                kind="vault_unavailable",
            ) from error
        return Fernet(self._load())

    def available(self) -> bool:
        try:
            self._fernet()
        except (VaultUnavailable, Exception):
            return False
        return True

    def seal(self, plaintext: str) -> str:
        if not isinstance(plaintext, str) or not plaintext:
            raise IntegrationError("Credencial vazia; nada foi gravado.", kind="invalid_secret")
        if len(plaintext) > 8192:
            raise IntegrationError("Credencial longa demais; nada foi gravado.", kind="invalid_secret")
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in plaintext):
            raise IntegrationError(
                "Credencial com espaço ou caractere de controle; nada foi gravado.",
                kind="invalid_secret",
            )
        return self._fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")

    def open(self, blob: str) -> str:
        try:
            return self._fernet().decrypt(blob.encode("ascii")).decode("utf-8")
        except Exception:
            raise VaultUnavailable(
                "Não foi possível decifrar a credencial: chave mestra trocada ou dado corrompido.",
                kind="vault_unavailable",
            ) from None


# --------------------------------------------------------------------------- manifesto auxiliar

#: Configuração comum aceita em qualquer integração, além das do manifesto.
COMMON_CONFIG_KEYS: tuple[str, ...] = (
    "default_model", "models_by_role", "timeout_seconds", "max_calls_per_day",
    "monthly_budget", "allow_insecure_localhost",
)

_MAX_HISTORY = 100
_SECRET_PLACEHOLDER = "••••••••"


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", str(value).strip().lower()).strip("-")
    return cleaned[:64] or "local"


@dataclass(slots=True)
class UsageCounters:
    calls: int = 0
    failures: int = 0
    tests: int = 0
    reads: int = 0
    writes: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    estimated_cost: float = 0.0
    period: str = ""
    day: str = ""
    calls_today: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls, "failures": self.failures, "tests": self.tests,
            "reads": self.reads, "writes": self.writes,
            "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
            "estimated_cost": round(self.estimated_cost, 6), "period": self.period,
            "day": self.day, "calls_today": self.calls_today,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UsageCounters":
        return cls(**{key: data.get(key, 0) for key in (
            "calls", "failures", "tests", "reads", "writes",
            "tokens_in", "tokens_out", "estimated_cost", "period",
            "day", "calls_today")})


def _period(now: datetime) -> str:
    return now.strftime("%Y-%m")


# --------------------------------------------------------------------------- centro


# Integrações que leem ou gravam arquivos do servidor: só owner/admin, e nunca dentro
# da pasta de dados (`.ai-agent`: contas, cofre, credenciais, banco, log de eventos).
FILESYSTEM_PROVIDERS = frozenset({"local_storage", "chatgpt_export", "claude_export"})
EXPORT_SUFFIXES = (".zip", ".json")


class IntegrationCenter:
    """Registro central de integrações, isolado por dono (usuário/organização)."""

    KIND = "state"
    ORIGIN = "integration_center"
    SCOPE_PREFIX = "integration"

    def __init__(
        self,
        storage,
        workspace: str | Path,
        *,
        owner: str = "local",
        transport: HttpTransport | None = None,
        connectors: dict[str, BaseConnector] | None = None,
        vault: SecretVault | None = None,
        now: Callable[[], datetime] | None = None,
        import_handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    ):
        self.storage = storage
        self.workspace = Path(workspace)
        self.owner = _slug(owner)
        self.connectors = connectors if connectors is not None else default_connectors(transport)
        self.vault = vault or SecretVault(self.workspace / "secrets")
        self._now = now or (lambda: datetime.now(UTC))
        self._import_handler = import_handler
        self._cache: dict[str, BaseConnector] = dict(self.connectors)

    # -- utilitários ------------------------------------------------------
    @property
    def scope(self) -> str:
        return f"{self.SCOPE_PREFIX}/{self.owner}"

    def _entity_id(self, provider: str) -> str:
        digest = hashlib.sha256(self.owner.encode("utf-8")).hexdigest()[:10]
        return f"INTG-{digest}-{provider}"

    def _find(self, provider: str) -> Entity | None:
        if provider not in self.connectors:
            raise IntegrationError(
                f"Integração desconhecida: {provider}.", kind="unknown_integration", status=404)
        entity = self.storage.get(self._entity_id(provider))
        if entity is None or entity.origin != self.ORIGIN or entity.scope != self.scope:
            return None
        return entity

    @staticmethod
    def _meta(entity: Entity | None) -> dict[str, Any]:
        if entity is None:
            return {"_present": False}
        data = dict(entity.metadata or {})
        data["_present"] = True
        data.setdefault("config", {})
        data.setdefault("grants", {"projects": [], "agents": []})
        data.setdefault("usage", {})
        data.setdefault("history", [])
        return data

    def _persist(self, provider: str, meta: dict[str, Any], *, event: str | None = None,
                 payload: dict[str, Any] | None = None) -> Entity:
        state = self.derive_state(provider, meta)
        meta.pop("_present", None)
        entity = Entity(
            id=self._entity_id(provider),
            kind=self.KIND,
            title=f"Integração {provider}",
            body=str(meta.get("description") or ""),
            status=state.value,
            scope=self.scope,
            origin=self.ORIGIN,
            tags=["integration", provider],
            metadata=meta,
        )
        saved = self.storage.save(entity)
        if event:
            self.storage.append_event(event, saved.id, payload or {"provider": provider})
        return saved

    # -- estado -----------------------------------------------------------
    def derive_state(self, provider: str, meta: dict[str, Any]) -> IntegrationState:
        connector = self.connectors[provider]
        manifest = connector.manifest
        if meta.get("_present") is False:
            # Nunca configurada nesta área de trabalho: não há o que avaliar.
            return IntegrationState.DESCONECTADA
        config = meta.get("config") or {}
        missing = [key for key in manifest.required_config if not config.get(key)]
        if missing:
            return IntegrationState.CONFIGURACAO_INCOMPLETA
        if manifest.requires_secret and not meta.get("sealed"):
            return IntegrationState.DESCONECTADA
        if not meta.get("authorized"):
            return IntegrationState.AGUARDANDO_AUTORIZACAO
        last_error = meta.get("last_error") or {}
        if last_error:
            if last_error.get("error_type") in {"invalid_credential", "credential_expired"}:
                return IntegrationState.CREDENCIAL_EXPIRADA
            return IntegrationState.COM_ERRO
        if meta.get("last_check_at"):
            return IntegrationState.FUNCIONANDO
        return IntegrationState.CONECTADA

    # -- visão pública ----------------------------------------------------
    def _view(self, provider: str, meta: dict[str, Any], *, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        connector = self.connectors[provider]
        manifest: ConnectorManifest = connector.manifest
        state = self.derive_state(provider, meta)
        config = dict(meta.get("config") or {})
        secret = meta.get("sealed")
        view: dict[str, Any] = {
            **manifest.to_dict(),
            "state": state.value,
            "state_label": STATE_LABELS[state],
            "configured": bool(config),
            "missing_config": [key for key in manifest.required_config if not config.get(key)],
            "secret": {
                "configured": bool(secret),
                "masked": _SECRET_PLACEHOLDER if secret else None,
                "vault_available": self.vault.available(),
                "vault_key_source": self.vault.key_source,
            },
            "authorized": bool(meta.get("authorized")),
            "grants": {
                "projects": list((meta.get("grants") or {}).get("projects") or []),
                "agents": list((meta.get("grants") or {}).get("agents") or []),
            },
            "config": {key: value for key, value in config.items()},
            "last_check_at": meta.get("last_check_at"),
            "last_error": meta.get("last_error"),
            "usage": UsageCounters.from_dict(meta.get("usage") or {}).to_dict(),
            "limits": {
                "max_calls_per_day": config.get("max_calls_per_day"),
                "monthly_budget": config.get("monthly_budget"),
            },
            "owner": self.owner,
        }
        if detail:
            view.update(detail)
        return view

    # -- API pública ------------------------------------------------------
    def catalog(self) -> list[dict[str, Any]]:
        """Todas as integrações disponíveis, com o estado real desta dona."""
        return [self._view(provider, self._meta(self._find(provider)))
                for provider in sorted(self.connectors)]

    def status(self, provider: str) -> dict[str, Any]:
        entity = self._find(provider)
        meta = self._meta(entity)
        detail: dict[str, Any] = {"history": list(meta.get("history") or [])[:20]}
        if entity is not None:
            detail["updated_at"] = entity.updated_at
            detail["created_at"] = entity.created_at
        return self._view(provider, meta, detail=detail)

    # -- arquivos do servidor ---------------------------------------------
    @property
    def storage_base(self) -> Path:
        """Pasta do workspace (a que contém `.ai-agent`): limite das raízes de arquivo."""
        return self.workspace.resolve().parent

    @property
    def protected_paths(self) -> list[Path]:
        return [self.workspace.resolve(), self.vault.directory.resolve()]

    def _require_privileged(self, provider: str) -> None:
        if provider not in FILESYSTEM_PROVIDERS:
            return
        from .request_context import current_actor
        actor = current_actor()
        if actor is None:
            return  # CLI ou painel --single-user (só loopback): o próprio dono da máquina
        if not set(actor.get("roles") or ()) & {"owner", "admin"}:
            raise IntegrationError(
                "Integrações que leem ou gravam arquivos do servidor exigem papel owner ou admin. "
                "Peça a um owner para configurar ou alterar o seu papel.", kind="forbidden", status=403)

    def _inside_protected(self, path: Path) -> bool:
        return any(path == item or path.is_relative_to(item) for item in self.protected_paths)

    def _check_fs_config(self, provider: str, key: str, value: str) -> str:
        path = Path(value).expanduser().resolve()
        if self._inside_protected(path):
            raise IntegrationError(
                f"{key} aponta para a pasta de dados do NEXUS (contas, cofre, credenciais). "
                "Escolha outra pasta dentro do workspace.", kind="invalid_config")
        if provider == "local_storage" and key == "root":
            base = self.storage_base
            if not (path == base or path.is_relative_to(base)):
                raise IntegrationError(
                    f"root deve ficar dentro da pasta do workspace ({base}). "
                    "Crie uma subpasta, por exemplo armazenamento/, e use-a.", kind="invalid_config")
            if not path.is_dir():
                raise IntegrationError("root não existe ou não é pasta.", kind="invalid_config")
        if key == "export_path":
            if path.suffix.lower() not in EXPORT_SUFFIXES or not path.is_file():
                raise IntegrationError("export_path deve ser um arquivo .zip ou .json existente.",
                                       kind="invalid_config")
        return str(path)

    def _runtime_config(self, provider: str, meta: dict[str, Any]) -> dict[str, Any]:
        """Configuração entregue ao conector, com os limites de arquivo reaplicados a cada uso
        (vale também para configuração antiga gravada antes desta regra)."""
        config = dict(meta.get("config") or {})
        if provider in FILESYSTEM_PROVIDERS:
            config["_allowed_base"] = str(self.storage_base)
            config["_protected"] = [str(item) for item in self.protected_paths]
        return config

    def _allowed_config_keys(self, provider: str) -> set[str]:
        manifest = self.connectors[provider].manifest
        return set(manifest.required_config) | set(manifest.optional_config) | set(COMMON_CONFIG_KEYS)

    def _validate_config(self, provider: str, config: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(config, dict):
            raise IntegrationError("config deve ser um objeto.", kind="invalid_config")
        allowed = self._allowed_config_keys(provider)
        unknown = sorted(key for key in config if key not in allowed)
        if unknown:
            raise IntegrationError(
                "Campo(s) de configuração não reconhecido(s): " + ", ".join(unknown) +
                ". Permitidos: " + ", ".join(sorted(allowed)) + ".",
                kind="invalid_config",
            )
        cleaned: dict[str, Any] = {}
        for key, value in config.items():
            if value is None or value == "":
                continue
            if key in {"timeout_seconds", "max_calls_per_day", "max_results"}:
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    raise IntegrationError(f"{key} deve ser inteiro.", kind="invalid_config") from None
                if number < 1 or number > (50 if key == "max_results" else 3600):
                    raise IntegrationError(
                        f"{key} deve ficar entre 1 e {50 if key == 'max_results' else 3600}.",
                        kind="invalid_config")
                cleaned[key] = number
            elif key == "monthly_budget":
                try:
                    budget = float(value)
                except (TypeError, ValueError):
                    raise IntegrationError("monthly_budget deve ser numérico.", kind="invalid_config") from None
                if budget < 0 or budget > 1_000_000:
                    raise IntegrationError("monthly_budget fora do intervalo aceito.", kind="invalid_config")
                cleaned[key] = budget
            elif key == "models_by_role":
                if not isinstance(value, dict) or len(value) > 64:
                    raise IntegrationError("models_by_role deve ser objeto com até 64 papéis.",
                                           kind="invalid_config")
                roles: dict[str, str] = {}
                for role, model in value.items():
                    if not isinstance(role, str) or not isinstance(model, str):
                        raise IntegrationError("models_by_role exige textos.", kind="invalid_config")
                    if not role or len(role) > 64 or len(model) > 200 or any(ord(c) < 32 for c in model):
                        raise IntegrationError("Papel ou modelo inválido em models_by_role.",
                                               kind="invalid_config")
                    roles[role] = model
                cleaned[key] = roles
            elif key == "allow_insecure_localhost":
                cleaned[key] = bool(value)
            else:
                if not isinstance(value, str):
                    raise IntegrationError(f"{key} deve ser texto.", kind="invalid_config")
                if len(value) > 4096 or any(ord(c) < 32 and c not in "\t" for c in value):
                    raise IntegrationError(f"{key} contém caracteres inválidos.", kind="invalid_config")
                if provider in FILESYSTEM_PROVIDERS and key in {"root", "export_path"}:
                    value = self._check_fs_config(provider, key, value)
                cleaned[key] = value
        return cleaned

    @staticmethod
    def _validate_secret(secret: Any) -> str:
        if not isinstance(secret, str) or not secret:
            raise IntegrationError("Credencial ausente ou não textual.", kind="invalid_secret")
        if len(secret) > 8192:
            raise IntegrationError("Credencial longa demais.", kind="invalid_secret")
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in secret):
            raise IntegrationError("Credencial com espaço ou caractere de controle.",
                                   kind="invalid_secret")
        return secret

    def configure(self, provider: str, *, config: dict[str, Any] | None = None,
                  secret: str | None = None, merge: bool = True) -> dict[str, Any]:
        """Grava configuração e (opcionalmente) a credencial cifrada.

        A configuração nova zera o teste anterior: o estado volta a
        `connected` até que `test()` confirme de novo.
        """
        self._require_privileged(provider)
        entity = self._find(provider)
        meta = self._meta(entity)
        manifest = self.connectors[provider].manifest
        if secret is not None:
            if not manifest.requires_secret:
                raise IntegrationError(
                    f"{manifest.name} não usa credencial.", kind="invalid_secret")
            self._validate_secret(secret)
            if not self.vault.available():
                raise VaultUnavailable(
                    "Cofre indisponível: defina NEXUS_VAULT_KEY ou libere o arquivo de chave "
                    "com permissão 0600. Nada foi gravado.",
                    kind="vault_unavailable", status=503)
            rotating = bool(meta.get("sealed"))
            meta["sealed"] = self.vault.seal(secret)
            meta["secret_length"] = len(secret)
            meta["secret_set_at"] = self._now().isoformat()
        if config is not None:
            incoming = self._validate_config(provider, config)
            merged = dict(meta.get("config") or {}) if merge else {}
            merged.update(incoming)
            meta["config"] = merged
            meta["last_check_at"] = None
            meta["last_error"] = None
        if not meta.get("config") and secret is None:
            raise IntegrationError("Nada para configurar: envie config ou secret.",
                                   kind="invalid_config")
        if manifest.requires_secret and not meta.get("sealed"):
            meta["authorized"] = False
        elif not manifest.write_operations:
            # Sem escrita não há risco a aprovar: fica autorizada ao configurar.
            meta.setdefault("authorized", True)
        meta.setdefault("authorized", bool(meta.get("authorized")))
        meta["description"] = manifest.description
        event = "integration_secret_rotated" if secret is not None and rotating else "integration_configured"
        self._persist(
            provider, meta, event=event,
            payload={"provider": provider, "config_keys": sorted(meta.get("config") or {}),
                     "secret_set": secret is not None, "by": self.owner},
        )
        return self.status(provider)

    def authorize(self, provider: str) -> dict[str, Any]:
        """Registra a autorização humana para usar a integração."""
        self._require_privileged(provider)
        entity = self._find(provider)
        meta = self._meta(entity)
        manifest = self.connectors[provider].manifest
        if manifest.requires_secret and not meta.get("sealed"):
            raise IntegrationError(
                "Configure a credencial antes de autorizar.", kind="configuration_incomplete")
        missing = [key for key in manifest.required_config if not (meta.get("config") or {}).get(key)]
        if missing:
            raise IntegrationError(
                "Configuração incompleta: falta " + ", ".join(missing) + ".",
                kind="configuration_incomplete")
        meta["authorized"] = True
        meta["authorized_at"] = self._now().isoformat()
        meta["last_error"] = None
        self._persist(provider, meta, event="integration_authorized",
                      payload={"provider": provider, "by": self.owner})
        return self.status(provider)

    def revoke(self, provider: str, *, forget: bool = False) -> dict[str, Any]:
        """Revoga a autorização e apaga a credencial cifrada do registro."""
        entity = self._find(provider)
        meta = self._meta(entity)
        if entity is None:
            raise IntegrationError("Integração ainda não configurada.", kind="unknown_integration",
                                   status=404)
        meta.pop("sealed", None)
        meta.pop("secret_length", None)
        meta.pop("secret_set_at", None)
        meta["authorized"] = False
        meta["last_check_at"] = None
        meta["last_error"] = None
        if forget:
            meta["config"] = {}
            meta["usage"] = UsageCounters().to_dict()
            meta["history"] = []
        self._persist(provider, meta, event="integration_revoked",
                      payload={"provider": provider, "by": self.owner, "forget": forget})
        return self.status(provider)

    def grant(self, provider: str, *, projects: Iterable[str] | None = None,
              agents: Iterable[str] | None = None) -> dict[str, Any]:
        """Define quais projetos e agentes podem usar a integração (vazio = todos)."""
        self._require_privileged(provider)
        entity = self._find(provider)
        meta = self._meta(entity)

        def clean(values: Iterable[str] | None) -> list[str]:
            if values is None:
                return []
            out: list[str] = []
            for value in values:
                text = str(value).strip()
                if not text or len(text) > 128:
                    raise IntegrationError("Grant inválido: identificador vazio ou longo.",
                                           kind="invalid_grant")
                out.append(text)
            return sorted(set(out))

        meta["grants"] = {"projects": clean(projects), "agents": clean(agents)}
        self._persist(provider, meta, event="integration_grant_changed",
                      payload={"provider": provider, **meta["grants"]})
        return self.status(provider)

    def _check_grants(self, meta: dict[str, Any], project: str | None, agent: str | None) -> None:
        grants = meta.get("grants") or {}
        projects = grants.get("projects") or []
        agents = grants.get("agents") or []
        if projects and (project is None or project not in projects):
            raise IntegrationError(
                "Este projeto não está autorizado a usar a integração.", kind="grant_denied",
                status=403)
        if agents and (agent is None or agent not in agents):
            raise IntegrationError(
                "Este agente não está autorizado a usar a integração.", kind="grant_denied",
                status=403)

    # -- teste ------------------------------------------------------------
    def test(self, provider: str) -> dict[str, Any]:
        """Executa a verificação real do provedor e registra o resultado."""
        self._require_privileged(provider)
        entity = self._find(provider)
        meta = self._meta(entity)
        connector = self.connectors[provider]
        manifest = connector.manifest
        missing = [key for key in manifest.required_config if not (meta.get("config") or {}).get(key)]
        if missing:
            raise IntegrationError(
                "Configuração incompleta: falta " + ", ".join(missing) + ".",
                kind="configuration_incomplete")
        secret = self._open_secret(meta)
        if manifest.requires_secret and not secret:
            raise IntegrationError("Credencial ausente.", kind="configuration_incomplete")
        started = time.monotonic()
        try:
            result = connector.test(self._runtime_config(provider, meta), secret)
        except ConnectorError as error:
            self._record_failure(provider, meta, error, operation="test")
            raise IntegrationError(str(error), kind=error.error_type,
                                   status=401 if error.error_type == "invalid_credential" else 400) from None
        duration = round((time.monotonic() - started) * 1000, 2)
        meta["last_check_at"] = self._now().isoformat()
        meta["last_error"] = None
        usage = UsageCounters.from_dict(meta.get("usage") or {})
        usage.tests += 1
        usage.period = _period(self._now())
        meta["usage"] = usage.to_dict()
        self._push_history(meta, {"at": meta["last_check_at"], "kind": "test", "ok": True,
                                  "duration_ms": duration})
        self._persist(provider, meta, event="integration_tested",
                      payload={"provider": provider, "duration_ms": duration})
        view = self.status(provider)
        view["test_result"] = result
        view["duration_ms"] = duration
        return view

    def _open_secret(self, meta: dict[str, Any]) -> str | None:
        blob = meta.get("sealed")
        if not blob:
            return None
        if not self.vault.available():
            raise VaultUnavailable(
                "Cofre indisponível: a credencial não pôde ser decifrada.",
                kind="vault_unavailable", status=503)
        return self.vault.open(str(blob))

    def _record_failure(self, provider: str, meta: dict[str, Any], error: ConnectorError,
                        *, operation: str) -> None:
        at = self._now().isoformat()
        meta["last_error"] = {
            "message": str(error),
            "error_type": error.error_type,
            "status": error.status,
            "operation": operation,
            "at": at,
        }
        usage = UsageCounters.from_dict(meta.get("usage") or {})
        usage.failures += 1
        usage.period = _period(self._now())
        meta["usage"] = usage.to_dict()
        self._push_history(meta, {"at": at, "kind": operation, "ok": False,
                                  "error_type": error.error_type, "message": str(error)})
        self._persist(provider, meta, event="integration_execution_failed",
                      payload={"provider": provider, "operation": operation,
                               "error_type": error.error_type, "status": error.status})

    @staticmethod
    def _push_history(meta: dict[str, Any], entry: dict[str, Any]) -> None:
        history = list(meta.get("history") or [])
        history.append(entry)
        meta["history"] = history[-_MAX_HISTORY:]

    # -- execução ---------------------------------------------------------
    def execute(self, provider: str, operation: str, arguments: dict[str, Any] | None = None,
                *, project: str | None = None, agent: str | None = None,
                approved: bool = False) -> dict[str, Any]:
        """Executa uma operação declarada, com escopo, limite e auditoria.

        Operações de escrita exigem `approved=True` (confirmação humana) além
        de a integração estar autorizada e o projeto/agente ter grant.
        """
        self._require_privileged(provider)
        entity = self._find(provider)
        meta = self._meta(entity)
        connector = self.connectors[provider]
        manifest = connector.manifest
        arguments = dict(arguments or {})
        if not isinstance(arguments, dict):
            raise IntegrationError("arguments deve ser objeto.", kind="invalid_input")

        state = self.derive_state(provider, meta)
        if state in {IntegrationState.DESCONECTADA, IntegrationState.CONFIGURACAO_INCOMPLETA}:
            raise IntegrationError(
                f"Integração {STATE_LABELS[state].lower()}: configure antes de executar.",
                kind="configuration_incomplete")
        if state == IntegrationState.AGUARDANDO_AUTORIZACAO:
            raise IntegrationError(
                "A integração aguarda autorização humana.", kind="not_authorized", status=403)
        if not meta.get("authorized"):
            raise IntegrationError("Integração não autorizada.", kind="not_authorized", status=403)
        if state in {IntegrationState.COM_ERRO, IntegrationState.CREDENCIAL_EXPIRADA}:
            raise IntegrationError(
                f"Integração em {STATE_LABELS[state].lower()}: execute o teste antes de novo uso.",
                kind="integration_unhealthy", status=409)

        is_write = operation in manifest.write_operations
        if operation not in manifest.read_operations and not is_write:
            raise IntegrationError(
                f"Operação não declarada para {manifest.name}: {operation}.",
                kind="unsupported_operation", status=400)
        if is_write and not approved:
            raise IntegrationError(
                "Operação de escrita exige aprovação humana explícita.",
                kind="approval_required", status=403)

        self._check_grants(meta, project, agent)
        config = self._runtime_config(provider, meta)
        self._check_budget(meta, config)
        secret = self._open_secret(meta)
        if manifest.requires_secret and not secret:
            raise IntegrationError("Credencial ausente.", kind="configuration_incomplete")
        if provider.endswith("_export") and self._import_handler is not None:
            config["_import_handler"] = self._import_handler

        started = time.monotonic()
        try:
            response = connector.execute(operation, config, secret, arguments)
        except ConnectorError as error:
            duration = round((time.monotonic() - started) * 1000, 2)
            self._record_failure(provider, meta, error, operation=operation)
            raise IntegrationError(str(error), kind=error.error_type,
                                   status=401 if error.error_type == "invalid_credential" else 400) from None
        duration = round((time.monotonic() - started) * 1000, 2)

        usage = UsageCounters.from_dict(meta.get("usage") or {})
        today = self._now().date().isoformat()
        if usage.day != today:
            usage.day, usage.calls_today = today, 0
        usage.calls_today += 1
        usage.calls += 1
        usage.period = _period(self._now())
        if is_write:
            usage.writes += 1
        else:
            usage.reads += 1
        usage_data = response.usage or {}
        for source, target in (("input_tokens", "tokens_in"), ("prompt_tokens", "tokens_in"),
                               ("input_token_count", "tokens_in"),
                               ("output_tokens", "tokens_out"), ("completion_tokens", "tokens_out"),
                               ("output_token_count", "tokens_out")):
            value = usage_data.get(source)
            if isinstance(value, (int, float)):
                setattr(usage, target, getattr(usage, target) + int(value))
        cost = usage_data.get("cost") or response.headers.get("x-nexus-cost")
        if isinstance(cost, (int, float)):
            usage.estimated_cost += float(cost)
        meta["usage"] = usage.to_dict()
        meta["last_error"] = None
        meta["last_used_at"] = self._now().isoformat()
        self._push_history(meta, {"at": meta["last_used_at"], "kind": operation,
                                  "ok": True, "duration_ms": duration,
                                  "project": project, "agent": agent,
                                  "write": is_write, "approved": bool(approved)})
        self._persist(provider, meta, event="integration_executed",
                      payload={"provider": provider, "operation": operation,
                               "duration_ms": duration, "write": is_write,
                               "approved": bool(approved), "project": project, "agent": agent,
                               "status": response.status})
        return {
            "provider": provider,
            "operation": operation,
            "write": is_write,
            "status": response.status,
            "duration_ms": duration,
            "data": response.data,
            "usage": response.usage,
            "state": self.derive_state(provider, meta).value,
        }

    def _check_budget(self, meta: dict[str, Any], config: dict[str, Any]) -> None:
        usage = UsageCounters.from_dict(meta.get("usage") or {})
        period = _period(self._now())
        cost_this_period = usage.estimated_cost if usage.period == period else 0.0
        budget = config.get("monthly_budget")
        if isinstance(budget, (int, float)) and cost_this_period >= float(budget):
            raise IntegrationError(
                "Limite mensal de consumo atingido; aumente monthly_budget ou aguarde a troca de período.",
                kind="limit_exceeded", status=429)
        limit = config.get("max_calls_per_day")
        day = self._now().date().isoformat()
        calls_today = usage.calls_today if usage.day == day else 0
        if isinstance(limit, int) and calls_today >= limit:
            raise IntegrationError(
                f"Limite diário de {limit} chamadas atingido.", kind="limit_exceeded", status=429)

    # -- histórico --------------------------------------------------------
    def history(self, provider: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), _MAX_HISTORY))
        ids = {self._entity_id(provider)} if provider else {
            self._entity_id(name) for name in self.connectors}
        entries: list[dict[str, Any]] = []
        for event in self.storage.events():
            if event.get("entity_id") in ids and str(event.get("event", "")).startswith("integration_"):
                payload = event.get("payload") or {}
                entries.append({
                    "event": event.get("event"),
                    "entity_id": event.get("entity_id"),
                    "timestamp": event.get("timestamp"),
                    "provider": payload.get("provider"),
                    "operation": payload.get("operation") or payload.get("error_type"),
                    "ok": "failed" not in str(event.get("event", "")),
                    "detail": {key: value for key, value in payload.items() if key != "provider"},
                })
        entries.reverse()
        return entries[:limit]

    def usage(self, provider: str) -> dict[str, Any]:
        meta = self._meta(self._find(provider))
        config = dict(meta.get("config") or {})
        return {
            "provider": provider,
            "usage": UsageCounters.from_dict(meta.get("usage") or {}).to_dict(),
            "limits": {"max_calls_per_day": config.get("max_calls_per_day"),
                       "monthly_budget": config.get("monthly_budget")},
            "last_used_at": meta.get("last_used_at"),
        }

    # -- seleção pelo orquestrador ---------------------------------------
    def select(self, capability: str, *, project: str | None = None,
               agent: str | None = None) -> str | None:
        """Escolhe a melhor integração saudável para uma capacidade.

        Prefere estado `Funcionando`; aceita `Conectada` (autorizada, ainda não
        verificada nesta sessão) como segunda opção, sempre respeitando grants.
        """
        wanted = str(capability).strip().lower()
        fallback: str | None = None
        for provider in sorted(self.connectors):
            manifest = self.connectors[provider].manifest
            if wanted not in {str(item).lower() for item in manifest.capabilities}:
                continue
            entity = self._find(provider)
            meta = self._meta(entity)
            state = self.derive_state(provider, meta)
            if state.value not in USABLE_STATES:
                continue
            try:
                self._check_grants(meta, project, agent)
            except IntegrationError:
                continue
            if state == IntegrationState.FUNCIONANDO:
                return provider
            fallback = fallback or provider
        return fallback

    def ready(self, *, project: str | None = None, agent: str | None = None) -> list[str]:
        """Integrações utilizáveis agora, respeitando grants."""
        out: list[str] = []
        for provider in sorted(self.connectors):
            meta = self._meta(self._find(provider))
            if self.derive_state(provider, meta).value not in USABLE_STATES:
                continue
            try:
                self._check_grants(meta, project, agent)
            except IntegrationError:
                continue
            out.append(provider)
        return out


# --------------------------------------------------------------------------- orquestrador

CAPABILITY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("repository", ("reposit", "repo", "github", "branch", "commit", "pull request", "código", "codigo")),
    ("security", ("segurança", "seguranca", "vulnerabilidade", "appsec", "semgrep", "gitleaks", "secret scan", "cve")),
    ("evidence", ("evidência", "evidencia", "custódia", "custodia", "relatório", "relatorio", "prova")),
    ("documents", ("documento", "arquivo", "armazenamento", "storage", "s3", "exportar", "importar")),
    ("conversations", ("chatgpt", "claude", "conversa", "exportação", "exportacao", "importar conversa")),
    ("models", ("modelo", "llm", "openai", "anthropic", "gemini", "resumo", "gerar texto")),
    ("text", ("texto", "resumir", "escrever", "traduzir")),
)


class IntegrationOrchestrator:
    """Descobre e seleciona integrações automaticamente para cada objetivo."""

    def __init__(self, center: IntegrationCenter, tools=None):
        self.center = center
        self.tools = tools

    @staticmethod
    def capabilities_for(objective: str) -> list[str]:
        text = str(objective or "").lower()
        found: list[str] = []
        for capability, keywords in CAPABILITY_KEYWORDS:
            if any(keyword in text for keyword in keywords) and capability not in found:
                found.append(capability)
        return found or ["text"]

    def plan(self, objective: str, *, project: str | None = None,
             agent: str | None = None) -> dict[str, Any]:
        """Monta o plano de integrações: pronto ou bloqueado, com o motivo real."""
        capabilities = self.capabilities_for(objective)
        steps: list[dict[str, Any]] = []
        selected: list[str] = []
        for index, capability in enumerate(capabilities, start=1):
            provider = self.center.select(capability, project=project, agent=agent)
            if provider:
                state = self.center.derive_state(
                    provider, self.center._meta(self.center._find(provider)))
                selected.append(provider)
                steps.append({
                    "step": index, "capability": capability, "status": "ready",
                    "integration": provider, "state": state.value,
                    "action": f"Usar {self.center.connectors[provider].manifest.name} para {capability}.",
                    "reason": None,
                })
            else:
                steps.append({
                    "step": index, "capability": capability, "status": "blocked",
                    "integration": None, "state": None,
                    "action": f"Preparar integração de {capability}.",
                    "reason": self._blocked_reason(capability, project, agent),
                })
        if self.tools is not None:
            for tool_step in self._tool_steps(objective, len(steps) + 1):
                steps.append(tool_step)
        return {
            "objective": objective,
            "project": project,
            "agent": agent,
            "capabilities": capabilities,
            "integrations_ready": sorted(set(selected)),
            "steps": steps,
            "blocked": sum(1 for step in steps if step["status"] == "blocked"),
            "ready": sum(1 for step in steps if step["status"] == "ready"),
            "automatic_selection": True,
        }

    def _blocked_reason(self, capability: str, project: str | None, agent: str | None) -> str:
        candidates = []
        for provider in sorted(self.center.connectors):
            manifest = self.center.connectors[provider].manifest
            if capability not in {str(item).lower() for item in manifest.capabilities}:
                continue
            meta = self.center._meta(self.center._find(provider))
            state = self.center.derive_state(provider, meta)
            missing = [key for key in manifest.required_config if not (meta.get("config") or {}).get(key)]
            if missing:
                candidates.append(f"{provider}: falta configurar {', '.join(missing)}.")
            elif not manifest.requires_secret and not meta.get("authorized"):
                candidates.append(f"{provider}: aguardando autorização.")
            elif manifest.requires_secret and not meta.get("sealed"):
                candidates.append(f"{provider}: credencial não gravada no cofre.")
            elif not meta.get("authorized"):
                candidates.append(f"{provider}: aguardando autorização.")
            elif state.value in {IntegrationState.COM_ERRO.value,
                                 IntegrationState.CREDENCIAL_EXPIRADA.value}:
                candidates.append(f"{provider}: {STATE_LABELS[state].lower()}; execute o teste.")
            else:
                candidates.append(f"{provider}: projeto ou agente sem grant.")
        if not candidates:
            return f"Nenhuma integração declarada para a capacidade {capability}."
        return " ".join(candidates[:3])


def build_center(storage, workspace: str | Path, *, owner: str = "local",
                 transport: HttpTransport | None = None) -> IntegrationCenter:
    """Ponto de entrada padrão usado pelo dashboard e pelos módulos."""
    return IntegrationCenter(storage, workspace, owner=owner, transport=transport)


__all__ = [
    "COMMON_CONFIG_KEYS", "IntegrationCenter", "IntegrationError", "IntegrationOrchestrator",
    "IntegrationState", "SecretVault", "UsageCounters", "VaultUnavailable",
    "STATE_LABELS", "USABLE_STATES", "build_center",
]
