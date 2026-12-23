"""Adaptadores de provedor concretos.

Cada um declara honestamente o que consegue fazer **sem** efeito colateral:
`availability()` nunca abre conexão, nunca gasta e nunca pede credencial.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .gateway import (Availability, InterfaceChanged, ProviderPort, ProviderTimeout,
                      ProviderUnavailable)

#: Rótulos de origem da chave. Mostram DE ONDE ela veio, nunca o valor.
_FONTE_PARAMETRO = "parâmetro"
_FONTE_AMBIENTE = "ambiente"
_FONTE_ARMAZENAMENTO = "armazenamento protegido"


def _omitir(texto: object, segredo: str | None) -> str:
    """Remove a credencial de qualquer texto que vá virar mensagem de erro."""
    texto = str(texto)
    if segredo:
        texto = texto.replace(segredo, "[credencial omitida]")
    return texto


class _ChaveBYOK:
    """Resolve a chave de API com precedência parâmetro > ambiente > armazenamento.

    O `credential_store` (ex.: `agent.credentials.CredentialStore`, ou qualquer
    objeto com `has(provider)` e `get(provider)`) só é consultado se a variável de
    ambiente não existir. `availability()` usa apenas `has()`; a chave só é
    decifrada em `send()`, no momento de montar o cabeçalho, e não fica guardada
    no objeto.
    """

    def _init_chave(self, api_key: str | None, env_var: str, credential_store: Any) -> None:
        if api_key:
            self.api_key, self._fonte_chave = api_key, _FONTE_PARAMETRO
        else:
            self.api_key = os.environ.get(env_var) or None
            self._fonte_chave = _FONTE_AMBIENTE if self.api_key else None
        self.credential_store = credential_store

    def _fonte_disponivel(self) -> str | None:
        if self.api_key:
            return self._fonte_chave
        if self.credential_store is None:
            return None
        try:
            return _FONTE_ARMAZENAMENTO if self.credential_store.has(self.name) else None
        except Exception:  # armazenamento inválido conta como ausente, sem derrubar o status
            return None

    def _chave_para_envio(self) -> str:
        if self.api_key:
            return self.api_key
        if self.credential_store is not None:
            try:
                chave = self.credential_store.get(self.name)
            except Exception as error:
                raise ProviderUnavailable(
                    "Não foi possível ler a credencial do armazenamento protegido "
                    f"({type(error).__name__}).", self.name) from None
            if chave:
                return chave
        raise ProviderUnavailable("Credencial ausente: nada foi enviado.", self.name)

    def __repr__(self) -> str:
        fonte = self._fonte_disponivel() or "ausente"
        return f"{type(self).__name__}(model={self.model!r}, credencial={fonte!r}, valor='***')"

    __str__ = __repr__


class ManualProvider(ProviderPort):
    """Fallback assistido de copiar e colar. Sempre disponível, nada sai da máquina.

    Não é um stub: é o caminho que cumpre o critério de saída da Fase 3 sem
    depender de nenhuma automação. O Gateway compila o contexto, entrega o
    prompt pronto, e `Gateway.complete()` registra a resposta colada com a mesma
    proveniência de um envio automático.
    """

    name = "manual"
    mode = "manual"

    def availability(self) -> Availability:
        return Availability(True, "Fluxo assistido: você leva o prompt e traz a resposta.", cost="nenhum")

    def capabilities(self) -> set[str]:
        return {"text", "coding", "qualquer-provedor"}

    def limits(self) -> dict[str, Any]:
        return {"max_input_tokens": None, "timeout_seconds": None, "cost": "nenhum",
                "nota": "limitado pelo que o destino aceitar colado"}

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        raise ProviderUnavailable(
            "O provedor manual não envia sozinho, por definição. "
            "Use `agent ask` para gerar o prompt e `agent answer` para registrar a resposta.",
            self.name)


class MockProvider(ProviderPort):
    """Duplo determinístico, para testes. Não faz rede."""

    name = "mock"
    mode = "auto"

    def __init__(self, reply: str | None = None, fail_with: Exception | None = None,
                 partial: str | None = None, resumes: bool = False):
        self.reply = reply
        self.fail_with = fail_with
        #: Trecho que o provedor chegou a produzir antes de cair. A §3.3 manda
        #: preservá-lo e marcá-lo como incompleto, em vez de descartar.
        self.partial = partial
        self.resumes_conversation = resumes
        #: Quantas vezes send() foi chamado. Serve para provar que uma falha de
        #: resultado incerto NÃO é repetida sozinha.
        self.calls = 0

    def availability(self) -> Availability:
        return Availability(True, "Duplo de teste; não faz chamada externa.", cost="nenhum")

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.fail_with:
            if self.partial:
                setattr(self.fail_with, "partial", self.partial)
            raise self.fail_with
        texto = self.reply if self.reply is not None else f"MOCK_OK: {len(prompt)} caracteres de prompt"
        return {"text": texto, "model": "mock-1", "usage": {"input_tokens": context.get("token_estimate"),
                                                            "output_tokens": len(texto) // 4}}


class OpenAIResponsesProvider(_ChaveBYOK, ProviderPort):
    """Adapter da Responses API, sem dependência de terceiros.

    Duas correções em relação ao código auditado:

    1. **Não há modelo padrão.** O `gpt-5.6-luna` que vinha embutido não existe no
       catálogo atual, então a primeira chamada real falharia no provedor, não no
       adapter. O identificador passa a ser configuração obrigatória — e a §10 do
       plano mestre proíbe fixar nome de modelo como requisito permanente.
    2. **Erros viram erros tipados do Gateway**, para que o Core distinga timeout,
       sessão expirada e mudança de interface.

    Este adapter faz chamada paga quando usado. Nada o constrói sozinho: só é
    exercido se o usuário pedir, com `OPENAI_MODEL` definido e a chave em
    `OPENAI_API_KEY` ou, na ausência dela, no `credential_store` opcional.
    """

    name = "openai"
    mode = "auto"

    def __init__(self, model: str | None = None, api_key: str | None = None,
                 base_url: str = "https://api.openai.com/v1", timeout: int = 120,
                 credential_store: Any = None):
        self.model = model or os.environ.get("OPENAI_MODEL")
        self._init_chave(api_key, "OPENAI_API_KEY", credential_store)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def availability(self) -> Availability:
        fonte = self._fonte_disponivel()
        faltando = [nome for nome, valor in (("OPENAI_API_KEY", fonte), ("OPENAI_MODEL", self.model)) if not valor]
        if faltando:
            return Availability(
                False,
                "Faltando: " + ", ".join(faltando) + ". O identificador de modelo é obrigatório e não tem padrão.",
                requires=faltando, cost="pago por token")
        return Availability(True, f"Pronto para {self.model} (chave: {fonte}).", cost="pago por token")

    def capabilities(self) -> set[str]:
        return {"text", "coding"}

    def limits(self) -> dict[str, Any]:
        return {"max_input_tokens": None, "timeout_seconds": self.timeout, "cost": "pago por token",
                "nota": "limites reais dependem do modelo; consulte o provedor"}

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        import json as _json
        import socket
        import urllib.request

        disponibilidade = self.availability()
        if not disponibilidade.available:
            raise ProviderUnavailable(disponibilidade.reason, self.name)
        chave = self._chave_para_envio()

        corpo = _json.dumps({"model": self.model,
                             "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}]}).encode()
        requisicao = urllib.request.Request(
            f"{self.base_url}/responses", data=corpo, method="POST",
            headers={"Authorization": f"Bearer {chave}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(requisicao, timeout=self.timeout) as resposta:
                dados = _json.load(resposta)
        except socket.timeout as error:
            raise ProviderTimeout(f"Sem resposta em {self.timeout}s", self.name) from error
        except urllib.error.HTTPError as error:
            detalhe = _omitir(error.read().decode(errors="replace"), chave)[:500]
            if error.code in (401, 403):
                raise ProviderUnavailable(f"Credencial recusada ({error.code})", self.name) from error
            if error.code == 429:
                raise ProviderTimeout(f"Limite de taxa ({error.code})", self.name) from error
            raise ProviderUnavailable(f"Erro do provedor ({error.code}): {detalhe}", self.name) from error
        except urllib.error.URLError as error:
            raise ProviderUnavailable(f"Rede indisponível: {_omitir(error.reason, chave)}", self.name) from error

        textos = [parte.get("text", "") for item in dados.get("output", [])
                  for parte in item.get("content", []) if parte.get("type") == "output_text"]
        if not textos:
            raise InterfaceChanged(
                "A resposta não trouxe nenhuma parte output_text; o formato da API pode ter mudado.", self.name)
        return {"text": "\n".join(textos).strip(), "model": dados.get("model", self.model),
                "usage": dados.get("usage") or {}}



class AnthropicMessagesProvider(_ChaveBYOK, ProviderPort):
    """Adapter BYOK da Messages API da Anthropic; nao reutiliza login Claude.ai.

    A disponibilidade e local e sem efeitos colaterais. O envio real exige
    ANTHROPIC_MODEL e a chave em ANTHROPIC_API_KEY ou, na ausencia dela, no
    `credential_store` opcional; gera cobranca da API do cliente.
    """

    name = "anthropic"
    mode = "auto"
    resumes_conversation = False

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        max_tokens: int | None = None,
        base_url: str = "https://api.anthropic.com/v1",
        api_version: str | None = None,
        timeout: int = 120,
        credential_store: Any = None,
    ):
        self.model = model or os.environ.get("ANTHROPIC_MODEL")
        self._init_chave(api_key, "ANTHROPIC_API_KEY", credential_store)
        raw_max_tokens = (
            max_tokens if max_tokens is not None
            else os.environ.get("ANTHROPIC_MAX_TOKENS", "4096")
        )
        try:
            self.max_tokens = int(raw_max_tokens)
        except (TypeError, ValueError):
            self.max_tokens = 0
        self.base_url = base_url.rstrip("/")
        self.api_version = (
            api_version or os.environ.get("ANTHROPIC_API_VERSION", "2026-10-21")
        )
        self.timeout = timeout

    def availability(self) -> Availability:
        source = self._fonte_disponivel()
        missing = [
            name for name, value in (
                ("ANTHROPIC_API_KEY", source),
                ("ANTHROPIC_MODEL", self.model),
            ) if not value
        ]
        if self.max_tokens < 1:
            missing.append("ANTHROPIC_MAX_TOKENS")
        if missing:
            return Availability(
                False,
                "Faltando ou invalido: " + ", ".join(missing)
                + ". A chave e o modelo sao configuracao BYOK; nao ha modelo padrao.",
                requires=missing,
                cost="pago por token",
            )
        return Availability(
            True, f"Pronto para {self.model} (chave: {source}).", cost="pago por token"
        )

    def capabilities(self) -> set[str]:
        return {"text", "coding"}

    def limits(self) -> dict[str, Any]:
        return {
            "max_input_tokens": None,
            "max_output_tokens": self.max_tokens,
            "timeout_seconds": self.timeout,
            "cost": "pago por token",
            "nota": "limites reais dependem do modelo; consulte a Anthropic",
        }

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        import json as _json
        import socket
        import urllib.request

        availability = self.availability()
        if not availability.available:
            raise ProviderUnavailable(availability.reason, self.name)
        key = self._chave_para_envio()

        body = _json.dumps({
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/messages",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "anthropic-version": self.api_version,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = _json.load(response)
        except socket.timeout as error:
            raise ProviderTimeout(
                f"Sem resposta em {self.timeout}s", self.name
            ) from error
        except urllib.error.HTTPError as error:
            detail = _omitir(error.read().decode(errors="replace"), key)[:500]
            if error.code in (401, 403):
                raise ProviderUnavailable(
                    f"Credencial recusada ({error.code})", self.name
                ) from error
            if error.code == 429 or error.code == 529 or error.code >= 500:
                raise ProviderTimeout(
                    f"Anthropic temporariamente indisponivel ({error.code}): {detail}",
                    self.name,
                ) from error
            raise ProviderUnavailable(
                f"Solicitacao rejeitada ({error.code}): {detail}", self.name
            ) from error
        except urllib.error.URLError as error:
            raise ProviderUnavailable(
                f"Rede indisponivel: {_omitir(error.reason, key)}", self.name
            ) from error

        texts = [
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        ]
        if not texts or not any(text.strip() for text in texts):
            raise InterfaceChanged(
                "A resposta nao trouxe blocos de texto; o formato da API pode ter mudado.",
                self.name,
            )
        return {
            "text": "\n".join(texts).strip(),
            "model": data.get("model", self.model),
            "usage": data.get("usage") or {},
            "provider_message_id": data.get("id"),
            "stop_reason": data.get("stop_reason"),
        }



class ClaudeCodeCLIProvider(ProviderPort):
    """Conector local ao binário oficial Claude Code, usando OAuth da assinatura.

    Não lê nem extrai tokens. A autenticação permanece sob controle do CLI
    oficial. O modo print é limitado a texto, sem ferramentas e sem persistir
    transcrições locais; o NEXUS mantém seu próprio histórico.
    """

    name = "claude_code"
    mode = "auto"
    resumes_conversation = False

    def __init__(
        self, executable: str = "claude", timeout: int = 180,
        status_timeout: float = 2.0, status_cache_seconds: float = 3.0,
    ):
        import shutil
        import threading
        self.executable_name = executable
        self.timeout = timeout
        self.status_timeout = status_timeout
        self.status_cache_seconds = status_cache_seconds
        self._which = shutil.which
        self._status_lock = threading.Lock()
        self._status_cached_at = 0.0
        self._status_cached: Availability | None = None

    @staticmethod
    def _environment() -> dict[str, str]:
        import os
        env = os.environ.copy()
        # Evita que uma chave de API no ambiente transforme silenciosamente
        # esta integração de assinatura em faturamento por API.
        for name in (
            "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY",
        ):
            env.pop(name, None)
        return env

    def _executable(self) -> str | None:
        return self._which(self.executable_name)

    def _check_availability(self, timeout: float) -> Availability:
        executable = self._executable()
        if not executable:
            return Availability(
                False, "Claude Code CLI não encontrado no PATH.",
                requires=["Claude Code CLI"], cost="incluído nos limites da assinatura",
            )
        import json
        try:
            check = subprocess.run(
                [executable, "auth", "status", "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
                env=self._environment(),
            )
            status = json.loads(check.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return Availability(
                False, "Não foi possível verificar a autenticação local do Claude Code.",
                requires=["autenticação Claude Code"], cost="incluído nos limites da assinatura",
            )
        method = str(status.get("authMethod") or "").lower()
        provider = str(status.get("apiProvider") or "").lower()
        if (
            not status.get("loggedIn")
            or method not in {"oauth", "claude.ai", "subscription"}
            or provider != "firstparty"
        ):
            return Availability(
                False,
                "Claude Code não está autenticado por OAuth first-party de assinatura. "
                "Entre com claude auth login usando sua conta Claude Pro/Max.",
                requires=["claude auth login (assinatura OAuth)"],
                cost="incluído nos limites da assinatura",
            )
        return Availability(
            True, "Autenticado pelo Claude Code oficial com OAuth da assinatura.",
            cost="consome os limites da assinatura Claude",
        )

    def availability(self) -> Availability:
        """Status rápido em cache curto: nunca segura a renderização do painel por 8s."""
        import time

        now = time.monotonic()
        with self._status_lock:
            if (
                self._status_cached is not None
                and now - self._status_cached_at < self.status_cache_seconds
            ):
                return self._status_cached
            result = self._check_availability(self.status_timeout)
            self._status_cached = result
            self._status_cached_at = time.monotonic()
            return result

    def capabilities(self) -> set[str]:
        return {"text", "coding"}

    def limits(self) -> dict[str, Any]:
        return {
            "max_input_tokens": None, "timeout_seconds": self.timeout,
            "cost": "incluído nos limites da assinatura",
            "nota": "sem ferramentas locais; respeita os limites de uso do plano",
        }

    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        import json

        # Revalida imediatamente antes do envio: o cache curto é só para UI/status.
        availability = self._check_availability(timeout=5.0)
        if not availability.available:
            raise ProviderUnavailable(availability.reason, self.name)
        executable = self._executable()
        command = [
            executable, "-p", "--output-format", "json",
            "--tools", "", "--permission-mode", "plan",
            "--no-session-persistence",
        ]
        try:
            completed = subprocess.run(
                command, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=self.timeout, check=False, env=self._environment(),
            )
        except subprocess.TimeoutExpired as error:
            raise ProviderTimeout(
                f"Claude Code não respondeu em {self.timeout}s; o resultado pode ser incerto.",
                self.name,
            ) from error
        except OSError as error:
            raise ProviderUnavailable("Não foi possível iniciar o Claude Code local.", self.name) from error
        if completed.returncode != 0:
            raise ProviderUnavailable(
                "Claude Code encerrou sem resposta válida. Verifique a sessão e os limites no aplicativo oficial.",
                self.name,
            )
        try:
            data = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise InterfaceChanged("Claude Code retornou formato JSON não reconhecido.", self.name) from error
        answer = str(data.get("result") or "").strip()
        if not answer:
            raise InterfaceChanged("Claude Code não retornou texto de resposta.", self.name)
        return {
            "text": answer,
            "model": data.get("model"),
            "usage": data.get("usage") or {},
            "provider_session_id": data.get("session_id"),
        }


class OpenCodeCLIProvider(ProviderPort):
    """Provedor local que dirige o CLI do OpenCode já instalado na máquina.

    Não usa chave de API: a autenticação é a do próprio plano do usuário, salva
    pelo CLI. Por isso `cost` é sempre "incluído nos limites do plano" — o NEXUS
    não tem como medir a cobrança de terceiros e não inventa zero (invariante S1).

    Segurança da execução:
    - um `opencode.json` de sandbox desliga **todas** as ferramentas do agente
      (`bash`, `write`, `edit`, `read`, `grep`, `glob`, `webfetch`…): o sub-processo
      só produz texto;
    - o processo roda com `cwd` no sandbox, nunca no workspace do usuário;
    - `--auto` não é passado, então nenhum permissão é concedida;
    - chaves de API de terceiros são removidas do ambiente do filho, para que a
      chamada caia no plano do CLI e não silenciosamente em faturamento por API.
    """

    name = "opencode"
    mode = "auto"
    resumes_conversation = True

    AGENT = "nexus-responder"
    DEFAULT_MODEL = "opencode/mimo-v2.6-flash-free"
    #: Variáveis que transformariam o plano local em cobrança por API.
    _CHAVES_DE_TERCEIROS = (
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY", "XAI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY",
    )

    def __init__(
        self,
        executable: str = "opencode",
        model: str | None = None,
        timeout: int = 300,
        status_timeout: float = 8.0,
        status_cache_seconds: float = 120.0,
        sandbox: str | Path | None = None,
    ):
        import threading

        self.executable_name = executable
        self.model = model or os.environ.get("NEXUS_OPENCODE_MODEL") or self.DEFAULT_MODEL
        self.timeout = timeout
        self.status_timeout = status_timeout
        self.status_cache_seconds = status_cache_seconds
        self._sandbox = Path(sandbox) if sandbox else None
        self._which = shutil.which
        self._status_lock = threading.Lock()
        self._status_cached_at = 0.0
        self._status_cached: Availability | None = None
        self._models_cache: list[str] | None = None
        self._models_cached_at = 0.0

    # ------------------------------------------------------------ ambiente
    @classmethod
    def _environment(cls) -> dict[str, str]:
        env = os.environ.copy()
        for name in cls._CHAVES_DE_TERCEIROS:
            env.pop(name, None)
        return env

    def _executable(self) -> str | None:
        return self._which(self.executable_name)

    @staticmethod
    def _sandbox_config() -> dict[str, Any]:
        return {
            "$schema": "https://opencode.ai/config.json",
            "agent": {
                OpenCodeCLIProvider.AGENT: {
                    "description": "Agente somente de texto, sem ferramentas, usado pelo NEXUS.",
                    "mode": "primary",
                    "tools": {name: False for name in (
                        "bash", "edit", "write", "read", "grep", "glob",
                        "patch", "webfetch", "task", "todowrite", "todoread",
                    )},
                }
            },
        }

    def sandbox_dir(self) -> Path:
        """Diretório fixo com o `opencode.json` que desliga as ferramentas."""
        if self._sandbox is None:
            self._sandbox = Path(tempfile.gettempdir()) / "nexus-opencode-sandbox"
        self._sandbox.mkdir(parents=True, exist_ok=True)
        config = self._sandbox / "opencode.json"
        payload = json.dumps(self._sandbox_config(), ensure_ascii=False, indent=2)
        try:
            if not config.exists() or config.read_text(encoding="utf-8") != payload:
                config.write_text(payload, encoding="utf-8")
        except OSError:
            # Sem como gravar a config: seguimos, mas a disponibilidade dirá
            # a verdade se o agente sem ferramentas não existir.
            pass
        return self._sandbox

    # -------------------------------------------------------- disponibilidade
    def _list_models(self, timeout: float | None = None) -> list[str]:

        now = time.monotonic()
        if self._models_cache is not None and now - self._models_cached_at < self.status_cache_seconds:
            return self._models_cache
        executable = self._executable()
        if not executable:
            return []
        try:
            completed = subprocess.run(
                [executable, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout or self.status_timeout, check=False,
                env=self._environment(), cwd=str(self.sandbox_dir()),
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        models = [line.strip() for line in (completed.stdout or "").splitlines()
                  if line.strip() and not line.startswith((" ", "\t"))]
        if completed.returncode != 0 or not models:
            return []
        self._models_cache, self._models_cached_at = models, now
        return models

    def available_models(self, limit: int = 200) -> list[str]:
        """Modelos que o CLI declara neste ambiente (consulta local, sem custo)."""
        return self._list_models()[: max(1, int(limit))]

    def _check_availability(self, timeout: float | None = None) -> Availability:
        executable = self._executable()
        if not executable:
            return Availability(
                False, "CLI do OpenCode não encontrado no PATH.",
                requires=["OpenCode CLI"], cost="incluído nos limites do plano",
            )
        models = self._list_models(timeout)
        if not models:
            return Availability(
                False, "O CLI do OpenCode não declarou nenhum modelo disponível. "
                       "Rode `opencode auth login` e confira `opencode models`.",
                requires=["plano do OpenCode autenticado"],
                cost="incluído nos limites do plano",
            )
        if self.model not in models:
            # Não falha: passa a usar o primeiro modelo que o CLI declara, e
            # `send()` reporta o modelo realmente usado.
            self.model = models[0]
        return Availability(
            True,
            f"Plano local do OpenCode com {len(models)} modelo(s); nenhuma chave de API "
            "é lida pelo NEXUS.",
            cost="incluído nos limites do plano do usuário",
        )

    def availability(self) -> Availability:
        """Status rápido em cache: nunca segura a renderização do painel."""
        now = time.monotonic()
        with self._status_lock:
            if (
                self._status_cached is not None
                and now - self._status_cached_at < self.status_cache_seconds
            ):
                return self._status_cached
            result = self._check_availability()
            self._status_cached = result
            self._status_cached_at = now
            return result

    def capabilities(self) -> set[str]:
        return {"text", "coding"}

    def limits(self) -> dict[str, Any]:
        return {
            "max_input_tokens": None,
            "timeout_seconds": self.timeout,
            "cost": "incluído nos limites do plano do usuário",
            "nota": "sem chave de API; o plano é do CLI local. Ferramentas desligadas no sub-processo.",
        }

    # ---------------------------------------------------------------- envio
    def send(self, prompt: str, context: dict[str, Any]) -> dict[str, Any]:

        availability = self._check_availability(timeout=self.status_timeout)
        if not availability.available:
            raise ProviderUnavailable(availability.reason, self.name)
        executable = self._executable()
        if not executable:
            raise ProviderUnavailable("CLI do OpenCode não encontrado no PATH.", self.name)

        command = [
            executable, "run", "--format", "json",
            "--agent", self.AGENT, "-m", self.model, "--archived",
        ]
        session = str(context.get("provider_session_id") or "").strip()
        if session and len(session) <= 128 and not any(c.isspace() for c in session):
            command += ["--session", session]
        command.append(prompt)

        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=self.timeout,
                check=False, env=self._environment(), cwd=str(self.sandbox_dir()),
            )
        except subprocess.TimeoutExpired as error:
            raise ProviderTimeout(
                f"OpenCode não respondeu em {self.timeout}s; o resultado pode ser incerto.",
                self.name,
            ) from error
        except OSError as error:
            raise ProviderUnavailable("Não foi possível iniciar o CLI do OpenCode local.",
                                      self.name) from error

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()
            tail = detail[-1][:200] if detail else "sem mensagem"
            raise ProviderUnavailable(
                f"OpenCode encerrou sem resposta válida (código {completed.returncode}): {tail}",
                self.name,
            )

        texts: list[str] = []
        usage: dict[str, Any] = {}
        session_id = None
        for line in (completed.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = event.get("part") or {}
            if event.get("type") == "text" and part.get("text"):
                texts.append(str(part["text"]))
            if event.get("type") == "step_finish":
                usage.update(part.get("tokens") or {})
                if part.get("cost") is not None:
                    usage["cost"] = part["cost"]
                reason = part.get("reason")
                if reason and reason != "stop":
                    usage["stop_reason"] = reason
            if part.get("sessionID"):
                session_id = part["sessionID"]

        answer = "\n".join(text for text in texts if text).strip()
        if not answer:
            raise InterfaceChanged("OpenCode não retornou texto de resposta.", self.name)
        return {
            "text": answer,
            "model": self.model,
            "usage": usage or None,
            "provider_session_id": session_id,
        }


__all__ = [
    "ManualProvider", "MockProvider", "OpenAIResponsesProvider",
    "AnthropicMessagesProvider", "ClaudeCodeCLIProvider", "OpenCodeCLIProvider",
]
