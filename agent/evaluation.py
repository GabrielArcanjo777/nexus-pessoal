from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Callable


@dataclass(slots=True)
class EvaluationResult:
    name: str
    passed: bool
    score: float
    duration_ms: int
    detail: str = ""


class Evaluator:
    def run(self, name: str, scenario: Callable[[], float], threshold: float = 1.0) -> EvaluationResult:
        started = time.perf_counter()
        try:
            score = float(scenario())
            return EvaluationResult(name, score >= threshold, score, int((time.perf_counter() - started) * 1000))
        except Exception as error:
            return EvaluationResult(name, False, 0.0, int((time.perf_counter() - started) * 1000), str(error))

    def suite(self, scenarios: dict[str, Callable[[], float]], threshold: float = 1.0) -> list[dict]:
        return [asdict(self.run(name, scenario, threshold)) for name, scenario in scenarios.items()]

