from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(slots=True)
class Settings:
    max_context_tokens: int = 8000
    reserved_output_tokens: int = 1500
    max_memory_tokens: int = 2500
    max_file_tokens: int = 4000
    chars_per_token: float = 4.0
    checkpoint_after_model_call: bool = True

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Settings":
        if path is None or not Path(path).exists():
            return cls()
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        allowed = {field.name for field in fields(cls)}
        unknown = set(data) - allowed
        if unknown:
            raise ValueError(f"Configurações desconhecidas: {sorted(unknown)}")
        settings = cls(**data)
        if settings.max_context_tokens <= settings.reserved_output_tokens:
            raise ValueError("O contexto deve ser maior que a reserva de saída")
        return settings

