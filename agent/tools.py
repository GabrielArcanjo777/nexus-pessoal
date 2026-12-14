from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path


class LocalTools:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _safe(self, path: str) -> Path:
        target = (self.root / path).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError("Caminho fora do projeto")
        return target

    def list_files(self) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts)

    def read_file(self, path: str, max_chars: int = 20000) -> str:
        return self._safe(path).read_text(encoding="utf-8")[:max_chars]

    def search_text(self, query: str) -> list[str]:
        result = subprocess.run(["rg", "-n", "--", query, str(self.root)], capture_output=True, text=True, check=False)
        return result.stdout.splitlines()[:100]

    def file_hash(self, path: str) -> str:
        return hashlib.sha256(self._safe(path).read_bytes()).hexdigest()

    def git(self, command: str) -> str:
        allowed = {"status": ["status", "--short"], "diff": ["diff", "--"], "changed": ["diff", "--name-only", "HEAD", "--"]}
        if command not in allowed:
            raise ValueError("Comando Git não permitido")
        result = subprocess.run(["git", *allowed[command]], cwd=self.root, capture_output=True, text=True, check=False)
        return result.stdout

