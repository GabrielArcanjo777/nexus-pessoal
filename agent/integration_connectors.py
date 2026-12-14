"""Conectores externos reais usados pela Central de Integrações do NEXUS.

Nenhum conector é executado ao ser importado. Chamadas de escrita são recusadas
pela Central sem aprovação explícita; esta camada implementa somente protocolo,
validação, limites e normalização de respostas.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable


class ConnectorError(RuntimeError):
    """Erro externo seguro para auditoria: nunca contém a credencial."""

    def __init__(self, message: str, *, status: int | None = None,
                 error_type: str = "connector_error", retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.error_type = error_type
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class ConnectorManifest:
    provider: str
    name: str
    description: str
    category: str
    auth_method: str
    capabilities: frozenset[str]
    required_config: tuple[str, ...] = ()
    optional_config: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    read_operations: frozenset[str] = frozenset()
    write_operations: frozenset[str] = frozenset()
    requires_secret: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider, "name": self.name, "description": self.description,
            "category": self.category, "auth_method": self.auth_method,
            "capabilities": sorted(self.capabilities),
            "required_config": list(self.required_config),
            "optional_config": list(self.optional_config),
            "permissions": list(self.permissions),
            "read_operations": sorted(self.read_operations),
            "write_operations": sorted(self.write_operations),
            "requires_secret": self.requires_secret,
        }


@dataclass(slots=True)
class ConnectorResponse:
    data: Any
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)


class HttpTransport:
    """Transporte JSON pequeno, sem redirects e com limite de resposta."""

    def __init__(self, *, timeout: float = 20.0, max_response_bytes: int = 5_000_000,
                 urlopen: Callable[..., Any] | None = None):
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        self._urlopen = urlopen or urllib.request.urlopen

    def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                payload: Any = None, form: dict[str, str] | None = None,
                secret: str | None = None, timeout: float | None = None) -> ConnectorResponse:
        method = method.upper()
        request_headers = {"Accept": "application/json", "User-Agent": "nexus-integration-center/1.0",
                           **(headers or {})}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        started = time.monotonic()
        try:
            with self._urlopen(request, timeout=timeout or self.timeout) as response:
                final = urllib.parse.urlsplit(response.geturl())
                original = urllib.parse.urlsplit(url)
                if (final.scheme, final.netloc) != (original.scheme, original.netloc):
                    raise ConnectorError("Redirecionamento para outra origem recusado.", error_type="redirect_refused")
                raw = response.read(self.max_response_bytes + 1)
                if len(raw) > self.max_response_bytes:
                    raise ConnectorError("Resposta do provedor excede o limite de tamanho.", error_type="response_too_large")
                body = json.loads(raw) if raw else None
                return ConnectorResponse(body, int(response.status), {k.lower(): v for k, v in response.headers.items()})
        except urllib.error.HTTPError as error:
            # O corpo pode conter eco da credencial; não o propagamos.
            try:
                error.close()
            except Exception:
                pass
            retry = error.headers.get("Retry-After") if error.headers else None
            retry_after = None
            if retry and retry.isdigit():
                retry_after = float(retry)
            kind = "invalid_credential" if error.code in {401, 403} else (
                "rate_limited" if error.code == 429 else "http_error")
            raise ConnectorError(
                f"O provedor respondeu HTTP {error.code} para {method}.",
                status=error.code, error_type=kind, retry_after=retry_after,
            ) from None
        except (socket.timeout, TimeoutError):
            raise ConnectorError("O provedor excedeu o tempo limite.", error_type="timeout") from None
        except urllib.error.URLError as error:
            reason = str(getattr(error, "reason", "rede indisponível"))
            if secret:
                reason = reason.replace(secret, "[credencial omitida]")
            raise ConnectorError(f"Falha de conexão: {reason[:180]}", error_type="network_error") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ConnectorError("O provedor devolveu uma resposta que não é JSON válido.",
                                 error_type="interface_changed") from None
        finally:
            _ = started  # latência é medida pela Central, inclusive em erros


class BaseConnector:
    manifest: ConnectorManifest

    def __init__(self, transport: HttpTransport | None = None):
        self.transport = transport or HttpTransport()

    @staticmethod
    def _secret(secret: str | None) -> str:
        if not secret:
            raise ConnectorError("Credencial ausente.", error_type="configuration_incomplete")
        return secret

    @staticmethod
    def _model(config: dict[str, Any]) -> str:
        model = str(config.get("default_model") or "").strip()
        if not model or len(model) > 200 or any(ord(c) < 32 for c in model):
            raise ConnectorError("Selecione um modelo válido antes de executar.",
                                 error_type="configuration_incomplete")
        return model

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        raise NotImplementedError

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")

    def models(self, config: dict[str, Any], secret: str | None) -> list[dict[str, Any]]:
        return []


class OpenAIConnector(BaseConnector):
    def __init__(self, transport: HttpTransport | None = None, *, compatible: bool = False):
        super().__init__(transport)
        self.compatible = compatible
        self.manifest = ConnectorManifest(
            provider="openai_compatible" if compatible else "openai",
            name="Endpoint compatível com OpenAI" if compatible else "OpenAI API",
            description="Modelos e geração pela API autorizada; não usa assinatura ChatGPT.",
            category="inteligência artificial", auth_method="api_key",
            capabilities=frozenset({"text", "coding", "models", "reasoning"}),
            required_config=("base_url",) if compatible else (),
            optional_config=("default_model", "base_url", "monthly_budget"),
            permissions=("models:read", "responses:write"),
            read_operations=frozenset({"list_models"}), write_operations=frozenset({"complete"}),
        )

    def _base(self, config: dict[str, Any]) -> str:
        default = "https://api.openai.com/v1"
        base = str(config.get("base_url") or default).rstrip("/")
        parsed = urllib.parse.urlsplit(base)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local and config.get("allow_insecure_localhost")):
            raise ConnectorError("A URL da API deve usar HTTPS.", error_type="configuration_incomplete")
        if not parsed.netloc or parsed.query or parsed.fragment:
            raise ConnectorError("URL da API inválida.", error_type="configuration_incomplete")
        return base

    def models(self, config: dict[str, Any], secret: str | None) -> list[dict[str, Any]]:
        key = self._secret(secret)
        response = self.transport.request("GET", self._base(config) + "/models",
                                          headers={"Authorization": f"Bearer {key}"}, secret=key)
        rows = response.data.get("data", []) if isinstance(response.data, dict) else []
        return [{"id": str(row.get("id")), "owned_by": row.get("owned_by")}
                for row in rows if isinstance(row, dict) and row.get("id")]

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        models = self.models(config, secret)
        selected = config.get("default_model")
        return {"ok": True, "models_visible": len(models),
                "default_model_visible": bool(selected and any(m["id"] == selected for m in models))}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        key = self._secret(secret)
        if operation == "list_models":
            return ConnectorResponse(self.models(config, key))
        if operation != "complete":
            raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")
        model = self._model(config)
        prompt = str(arguments.get("prompt") or "")
        if not prompt or len(prompt) > 1_000_000:
            raise ConnectorError("prompt é obrigatório e deve ter até 1 MB.", error_type="invalid_input")
        base = self._base(config)
        if self.compatible:
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
            response = self.transport.request("POST", base + "/chat/completions", payload=payload,
                                              headers={"Authorization": f"Bearer {key}"}, secret=key,
                                              timeout=float(config.get("timeout_seconds", 120)))
            try:
                text = response.data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise ConnectorError("Resposta sem choices[0].message.content.", error_type="interface_changed") from None
            usage = response.data.get("usage") or {}
        else:
            payload = {"model": model, "input": [{"role": "user", "content": [
                {"type": "input_text", "text": prompt}]}]}
            response = self.transport.request("POST", base + "/responses", payload=payload,
                                              headers={"Authorization": f"Bearer {key}"}, secret=key,
                                              timeout=float(config.get("timeout_seconds", 120)))
            texts = [part.get("text", "") for item in response.data.get("output", [])
                     for part in item.get("content", []) if part.get("type") == "output_text"]
            if not texts:
                raise ConnectorError("Resposta sem output_text.", error_type="interface_changed")
            text = "\n".join(texts).strip()
            usage = response.data.get("usage") or {}
        return ConnectorResponse({"text": text, "model": response.data.get("model", model)},
                                 usage=usage if isinstance(usage, dict) else {})


class AnthropicConnector(BaseConnector):
    manifest = ConnectorManifest(
        provider="anthropic", name="Anthropic API", category="inteligência artificial",
        description="Claude pela Messages API e chave própria; não reutiliza login Claude.ai.",
        auth_method="api_key", capabilities=frozenset({"text", "coding", "models", "reasoning"}),
        optional_config=("default_model", "base_url", "api_version", "max_tokens", "monthly_budget"),
        permissions=("models:read", "messages:write"), read_operations=frozenset({"list_models"}),
        write_operations=frozenset({"complete"}),
    )

    @staticmethod
    def _headers(key: str, config: dict[str, Any]) -> dict[str, str]:
        return {"x-api-key": key, "anthropic-version": str(config.get("api_version") or "2023-06-01")}

    def _base(self, config: dict[str, Any]) -> str:
        base = str(config.get("base_url") or "https://api.anthropic.com/v1").rstrip("/")
        parsed = urllib.parse.urlsplit(base)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local and config.get("allow_insecure_localhost")):
            raise ConnectorError("A URL da API deve usar HTTPS.", error_type="configuration_incomplete")
        return base

    def models(self, config: dict[str, Any], secret: str | None) -> list[dict[str, Any]]:
        key = self._secret(secret)
        response = self.transport.request("GET", self._base(config) + "/models",
                                          headers=self._headers(key, config), secret=key)
        rows = response.data.get("data", []) if isinstance(response.data, dict) else []
        return [{"id": row.get("id"), "display_name": row.get("display_name")}
                for row in rows if isinstance(row, dict) and row.get("id")]

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        models = self.models(config, secret)
        selected = config.get("default_model")
        return {"ok": True, "models_visible": len(models),
                "default_model_visible": bool(selected and any(m["id"] == selected for m in models))}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        key = self._secret(secret)
        if operation == "list_models":
            return ConnectorResponse(self.models(config, key))
        if operation != "complete":
            raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")
        model = self._model(config)
        prompt = str(arguments.get("prompt") or "")
        if not prompt or len(prompt) > 1_000_000:
            raise ConnectorError("prompt é obrigatório e deve ter até 1 MB.", error_type="invalid_input")
        max_tokens = int(config.get("max_tokens") or 4096)
        if not 1 <= max_tokens <= 200_000:
            raise ConnectorError("max_tokens inválido.", error_type="invalid_input")
        response = self.transport.request(
            "POST", self._base(config) + "/messages",
            headers=self._headers(key, config), secret=key,
            payload={"model": model, "max_tokens": max_tokens,
                     "messages": [{"role": "user", "content": prompt}]},
            timeout=float(config.get("timeout_seconds", 120)),
        )
        texts = [part.get("text", "") for part in response.data.get("content", [])
                 if isinstance(part, dict) and part.get("type") == "text"]
        if not texts:
            raise ConnectorError("Resposta Anthropic sem bloco de texto.", error_type="interface_changed")
        return ConnectorResponse({"text": "\n".join(texts), "model": response.data.get("model", model)},
                                 usage=response.data.get("usage") or {})


class GeminiConnector(BaseConnector):
    manifest = ConnectorManifest(
        provider="gemini", name="Google Gemini API", category="inteligência artificial",
        description="Modelos Gemini pela API oficial e chave própria.", auth_method="api_key",
        capabilities=frozenset({"text", "coding", "models", "multimodal"}),
        optional_config=("default_model", "base_url", "monthly_budget"),
        permissions=("models:read", "generateContent:write"), read_operations=frozenset({"list_models"}),
        write_operations=frozenset({"complete"}),
    )

    def _base(self, config: dict[str, Any]) -> str:
        base = str(config.get("base_url") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        parsed = urllib.parse.urlsplit(base)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local and config.get("allow_insecure_localhost")):
            raise ConnectorError("A URL da API deve usar HTTPS.", error_type="configuration_incomplete")
        return base

    def models(self, config: dict[str, Any], secret: str | None) -> list[dict[str, Any]]:
        key = self._secret(secret)
        response = self.transport.request("GET", self._base(config) + "/models",
                                          headers={"x-goog-api-key": key}, secret=key)
        rows = response.data.get("models", []) if isinstance(response.data, dict) else []
        return [{"id": str(row.get("name", "")).removeprefix("models/"),
                 "display_name": row.get("displayName"),
                 "methods": row.get("supportedGenerationMethods", [])}
                for row in rows if isinstance(row, dict) and row.get("name")]

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        models = self.models(config, secret)
        selected = config.get("default_model")
        return {"ok": True, "models_visible": len(models),
                "default_model_visible": bool(selected and any(m["id"] == selected for m in models))}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        key = self._secret(secret)
        if operation == "list_models":
            return ConnectorResponse(self.models(config, key))
        if operation != "complete":
            raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")
        model = self._model(config)
        prompt = str(arguments.get("prompt") or "")
        if not prompt or len(prompt) > 1_000_000:
            raise ConnectorError("prompt é obrigatório e deve ter até 1 MB.", error_type="invalid_input")
        quoted = urllib.parse.quote(model, safe="-._:")
        response = self.transport.request(
            "POST", self._base(config) + f"/models/{quoted}:generateContent",
            headers={"x-goog-api-key": key}, secret=key,
            payload={"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
            timeout=float(config.get("timeout_seconds", 120)),
        )
        texts = [part.get("text", "") for candidate in response.data.get("candidates", [])
                 for part in (candidate.get("content") or {}).get("parts", [])
                 if isinstance(part, dict) and part.get("text")]
        if not texts:
            raise ConnectorError("Resposta Gemini sem texto; pode ter sido bloqueada pelo provedor.",
                                 error_type="empty_or_blocked_response")
        return ConnectorResponse({"text": "\n".join(texts), "model": model},
                                 usage=response.data.get("usageMetadata") or {})


def _repository(arguments: dict[str, Any]) -> str:
    repository = str(arguments.get("repository") or "").strip()
    parts = repository.split("/")
    if len(parts) != 2 or not all(parts) or any(len(p) > 100 for p in parts):
        raise ConnectorError("repository deve ter o formato owner/repo.", error_type="invalid_input")
    if any(not all(c.isalnum() or c in "-._" for c in p) for p in parts):
        raise ConnectorError("Nome de repositório inválido.", error_type="invalid_input")
    return repository


class GitHubConnector(BaseConnector):
    manifest = ConnectorManifest(
        provider="github", name="GitHub", category="desenvolvimento",
        description="Repositórios, arquivos, branches, commits, issues, PRs e CI pela API oficial.",
        auth_method="oauth_device_or_token", capabilities=frozenset({"repository", "issues", "pull_requests", "ci", "code_read"}),
        optional_config=("base_url", "oauth_client_id", "repositories", "monthly_budget"),
        permissions=("repo:read", "issues:write", "pull_requests:write", "actions:read"),
        read_operations=frozenset({"get_repository", "get_contents", "branches", "commits", "issues", "pull_requests", "ci_runs"}),
        write_operations=frozenset({"create_issue", "create_branch", "create_pull_request"}),
    )

    def _base(self, config: dict[str, Any]) -> str:
        base = str(config.get("base_url") or "https://api.github.com").rstrip("/")
        parsed = urllib.parse.urlsplit(base)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local and config.get("allow_insecure_localhost")):
            raise ConnectorError("A URL do GitHub deve usar HTTPS.", error_type="configuration_incomplete")
        return base

    @staticmethod
    def _headers(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}", "X-GitHub-Api-Version": "2022-11-28",
                "Accept": "application/vnd.github+json"}

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        key = self._secret(secret)
        response = self.transport.request("GET", self._base(config) + "/user",
                                          headers=self._headers(key), secret=key)
        data = response.data if isinstance(response.data, dict) else {}
        scopes = response.headers.get("x-oauth-scopes", "")
        return {"ok": True, "account": data.get("login"), "account_id": data.get("id"),
                "granted_scopes": [v.strip() for v in scopes.split(",") if v.strip()],
                "rate_limit_remaining": response.headers.get("x-ratelimit-remaining")}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        key = self._secret(secret)
        repo = _repository(arguments)
        base = self._base(config) + "/repos/" + repo
        headers = self._headers(key)

        def request(method: str, path: str, payload: Any = None) -> ConnectorResponse:
            query = arguments.get("query") or {}
            if query:
                if not isinstance(query, dict):
                    raise ConnectorError("query deve ser objeto.", error_type="invalid_input")
                path += "?" + urllib.parse.urlencode(query)
            return self.transport.request(method, base + path, headers=headers, payload=payload,
                                          secret=key, timeout=float(config.get("timeout_seconds", 30)))

        if operation == "get_repository":
            return request("GET", "")
        if operation == "get_contents":
            path = str(arguments.get("path") or "")
            if ".." in path.split("/") or path.startswith("/"):
                raise ConnectorError("path fora do repositório.", error_type="invalid_input")
            query = "?" + urllib.parse.urlencode({"ref": arguments["ref"]}) if arguments.get("ref") else ""
            return request("GET", "/contents/" + urllib.parse.quote(path, safe="/") + query)
        routes = {"branches": "/branches", "commits": "/commits", "issues": "/issues?state=all",
                  "pull_requests": "/pulls?state=all", "ci_runs": "/actions/runs"}
        if operation in routes:
            return request("GET", routes[operation])
        if operation == "create_issue":
            title = str(arguments.get("title") or "").strip()
            if not title or len(title) > 256:
                raise ConnectorError("Título da issue inválido.", error_type="invalid_input")
            return request("POST", "/issues", {"title": title, "body": str(arguments.get("body") or "")[:65536]})
        if operation == "create_branch":
            branch = str(arguments.get("branch") or "").strip()
            source = str(arguments.get("source") or "HEAD").strip()
            if not branch or branch.startswith("-") or ".." in branch or any(c.isspace() for c in branch):
                raise ConnectorError("Nome de branch inválido.", error_type="invalid_input")
            ref = request("GET", "/git/ref/heads/" + urllib.parse.quote(source, safe="/"))
            sha = (ref.data.get("object") or {}).get("sha") if isinstance(ref.data, dict) else None
            if not sha:
                raise ConnectorError("Branch de origem não encontrada.", error_type="invalid_input")
            return request("POST", "/git/refs", {"ref": "refs/heads/" + branch, "sha": sha})
        if operation == "create_pull_request":
            title = str(arguments.get("title") or "").strip()
            head, base_branch = str(arguments.get("head") or ""), str(arguments.get("base") or "")
            if not title or not head or not base_branch:
                raise ConnectorError("PR exige title, head e base.", error_type="invalid_input")
            return request("POST", "/pulls", {"title": title, "head": head, "base": base_branch,
                                               "body": str(arguments.get("body") or "")[:65536]})
        raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")


def _fs_limits(config: dict[str, Any]):
    """Limites injetados pela Central: pasta-base permitida e pastas protegidas."""
    from pathlib import Path
    base = config.get("_allowed_base")
    protected = [Path(item).resolve() for item in (config.get("_protected") or [])]
    return (Path(base).resolve() if base else None), protected


def _is_protected(path, protected) -> bool:
    return any(path == item or path.is_relative_to(item) for item in protected)


class LocalStorageConnector(BaseConnector):
    manifest = ConnectorManifest(
        provider="local_storage", name="Armazenamento local controlado", category="armazenamento",
        description="Documentos, relatórios e evidências com hash e contenção de caminho.",
        auth_method="filesystem_acl", capabilities=frozenset({"documents", "evidence", "reports", "versioning"}),
        required_config=("root",), optional_config=(), permissions=("files:read", "files:write"),
        read_operations=frozenset({"read_file", "list_files"}), write_operations=frozenset({"write_file"}),
        requires_secret=False,
    )

    @staticmethod
    def _root(config: dict[str, Any]):
        from pathlib import Path
        root = Path(str(config.get("root") or "")).expanduser().resolve()
        base, protected = _fs_limits(config)
        if base is not None and not (root == base or root.is_relative_to(base)):
            raise ConnectorError("A raiz configurada está fora da pasta do workspace. Reconfigure com uma "
                                 "subpasta do workspace.", error_type="configuration_incomplete")
        if _is_protected(root, protected):
            raise ConnectorError("A raiz configurada é a pasta de dados do NEXUS. Reconfigure com outra "
                                 "subpasta do workspace.", error_type="configuration_incomplete")
        if not root.is_dir():
            raise ConnectorError("Diretório de armazenamento inexistente.", error_type="configuration_incomplete")
        return root

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        root = self._root(config)
        return {"ok": True, "root": str(root), "writable": bool(__import__("os").access(root, __import__("os").W_OK))}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        import hashlib
        root = self._root(config)
        _, protected = _fs_limits(config)
        if operation == "list_files":
            files = [{"path": str(p.relative_to(root)), "size": p.stat().st_size}
                     for p in root.rglob("*")
                     if p.is_file() and not p.is_symlink() and not _is_protected(p.resolve(), protected)]
            return ConnectorResponse(files[:5000])
        relative = str(arguments.get("path") or "")
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ConnectorError("Caminho fora do armazenamento autorizado.", error_type="invalid_input")
        if _is_protected(target, protected) or _is_protected(target.parent, protected):
            raise ConnectorError("Caminho dentro da pasta de dados do NEXUS: acesso negado.",
                                 error_type="invalid_input")
        if operation == "read_file":
            if not target.is_file() or target.is_symlink():
                raise ConnectorError("Arquivo não encontrado.", error_type="not_found")
            data = target.read_bytes()
            if len(data) > 20_000_000:
                raise ConnectorError("Arquivo excede 20 MB.", error_type="response_too_large")
            return ConnectorResponse({"path": relative, "content_base64": __import__("base64").b64encode(data).decode(),
                                      "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
        if operation == "write_file":
            import base64
            try:
                data = base64.b64decode(str(arguments.get("content_base64") or ""), validate=True)
            except Exception:
                raise ConnectorError("content_base64 inválido.", error_type="invalid_input") from None
            if len(data) > 20_000_000:
                raise ConnectorError("Arquivo excede 20 MB.", error_type="response_too_large")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".nexus-tmp")
            temporary.write_bytes(data)
            temporary.replace(target)
            return ConnectorResponse({"path": relative, "sha256": hashlib.sha256(data).hexdigest(),
                                      "size": len(data)}, status=201)
        raise ConnectorError(f"Operação não suportada: {operation}", error_type="unsupported_operation")


class ExportConnector(BaseConnector):
    """Conector de exportações manuais; não declara sincronização ou API de consumo."""

    def __init__(self, provider: str, transport: HttpTransport | None = None):
        super().__init__(transport)
        self.manifest = ConnectorManifest(
            provider=provider, name="ChatGPT — exportação autorizada" if provider == "chatgpt_export" else "Claude — exportação autorizada",
            category="conversas e conhecimento", description="Importação manual de exportação do usuário, com proveniência e deduplicação; não é sincronização automática.",
            auth_method="user_export", capabilities=frozenset({"manual_import", "conversations", "projects", "memory_extraction"}),
            required_config=("export_path",), permissions=("local_export:read",),
            read_operations=frozenset({"inspect_export"}),
            # Consolidar na memória é escrita: exige a confirmação humana da Central.
            write_operations=frozenset({"import"}), requires_secret=False,
        )

    def test(self, config: dict[str, Any], secret: str | None) -> dict[str, Any]:
        from pathlib import Path
        import zipfile
        path = Path(str(config.get("export_path") or "")).expanduser().resolve()
        _, protected = _fs_limits(config)
        if _is_protected(path, protected) or path.suffix.lower() not in (".zip", ".json"):
            raise ConnectorError("export_path deve ser um .zip ou .json fora da pasta de dados do NEXUS.",
                                 error_type="invalid_input")
        if not path.is_file():
            raise ConnectorError("Arquivo de exportação não encontrado.", error_type="not_found")
        if path.suffix.lower() == ".zip" and not zipfile.is_zipfile(path):
            raise ConnectorError("ZIP de exportação inválido.", error_type="invalid_input")
        return {"ok": True, "mode": "manual_import", "automatic_sync": False, "file_name": path.name}

    def execute(self, operation: str, config: dict[str, Any], secret: str | None,
                arguments: dict[str, Any]) -> ConnectorResponse:
        if operation == "inspect_export":
            return ConnectorResponse(self.test(config, secret))
        # A Central injeta o serviço que conhece o registro central de projetos.
        handler = config.get("_import_handler")
        if operation == "import" and callable(handler):
            self.test(config, secret)  # mesmos limites de caminho antes de ler o arquivo
            return ConnectorResponse(handler(config, arguments))
        raise ConnectorError("Importação não ligada ao registro central.", error_type="unsupported_operation")


def default_connectors(transport: HttpTransport | None = None) -> dict[str, BaseConnector]:
    instances: list[BaseConnector] = [
        OpenAIConnector(transport), AnthropicConnector(transport), GeminiConnector(transport),
        OpenAIConnector(transport, compatible=True), GitHubConnector(transport),
        LocalStorageConnector(transport), ExportConnector("chatgpt_export", transport),
        ExportConnector("claude_export", transport),
    ]
    return {item.manifest.provider: item for item in instances}


__all__ = [
    "BaseConnector", "ConnectorError", "ConnectorManifest", "ConnectorResponse", "HttpTransport",
    "OpenAIConnector", "AnthropicConnector", "GeminiConnector", "GitHubConnector",
    "LocalStorageConnector", "ExportConnector",
    "default_connectors",
]
