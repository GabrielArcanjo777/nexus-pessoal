from __future__ import annotations

import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(slots=True)
class VerificationResult:
    command: list[str]
    passed: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int

    def to_dict(self) -> dict:
        return asdict(self)


class DeterministicVerifier:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def run(self, command: list[str], timeout: int = 120) -> VerificationResult:
        allowed = {"python", "python3", "git", "ruff", "mypy"}
        if not command or Path(command[0]).name not in allowed:
            raise ValueError("Comando de verificação não permitido")
        started = time.perf_counter()
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=timeout, check=False)
        return VerificationResult(command, result.returncode == 0, result.returncode, result.stdout[-10000:], result.stderr[-10000:], int((time.perf_counter() - started) * 1000))

