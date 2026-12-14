from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ModelOption:
    name: str
    capabilities: set[str]
    input_per_million: float
    output_per_million: float
    priority: int = 0


class CostRouter:
    def choose(self, options: list[ModelOption], capability: str, input_tokens: int, output_tokens: int, max_cost: float) -> ModelOption:
        candidates = []
        for option in options:
            cost = input_tokens / 1_000_000 * option.input_per_million + output_tokens / 1_000_000 * option.output_per_million
            if capability in option.capabilities and cost <= max_cost:
                candidates.append((option.priority, cost, option))
        if not candidates:
            raise ValueError("Nenhum modelo atende capacidade e orçamento")
        return sorted(candidates, key=lambda item: (-item[0], item[1]))[0][2]

