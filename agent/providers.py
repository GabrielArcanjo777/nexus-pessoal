from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from .runtime import ModelProvider


class OpenAICompatibleProvider(ModelProvider):
    """Adapter da Responses API para o `Orchestrator` V1, sem dependência externa.

    Prefira `agent.adapters.OpenAIResponsesProvider`, que fala a `ProviderPort` do
    Gateway e devolve erros tipados. Este permanece para o caminho V1 do `runtime`.

    Não há modelo padrão: o `gpt-5.6-luna` que vinha embutido não existe no
    catálogo atual, então a primeira chamada real falharia no provedor, em vez de
    falhar aqui, de imediato e com mensagem clara.
    """

    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str = "https://api.openai.com/v1"):
        self.model = model or os.environ.get("OPENAI_MODEL")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY")
        self.base_url = base_url.rstrip("/")
        if not self.api_key:
            raise ValueError("Defina OPENAI_API_KEY para usar o provedor real")
        if not self.model:
            raise ValueError("Defina OPENAI_MODEL: o identificador de modelo é configuração obrigatória, sem padrão")

    def execute(self, prompt: str, context: dict[str, Any]) -> str:
        payload = json.dumps({"model": self.model, "input": [{"role": "user", "content": [{"type": "input_text", "text": self._input(prompt, context)}]}]}).encode()
        request = urllib.request.Request(f"{self.base_url}/responses", data=payload, headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:2000]
            raise RuntimeError(f"Erro do provedor ({error.code}): {detail}") from error
        texts = [part.get("text", "") for item in data.get("output", []) for part in item.get("content", []) if part.get("type") == "output_text"]
        return "\n".join(texts).strip()

    @staticmethod
    def _input(prompt: str, context: dict[str, Any]) -> str:
        return f"TAREFA:\n{prompt}\n\nCONTEXTO COMPILADO:\n{json.dumps(context, ensure_ascii=False)}"

    def capabilities(self) -> set[str]:
        return {"text", "coding"}
