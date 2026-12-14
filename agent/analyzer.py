from __future__ import annotations

import ast
from pathlib import Path


class PythonAnalyzer:
    def analyze(self, path: str | Path) -> dict:
        source = Path(path).read_text(encoding="utf-8")
        tree = ast.parse(source)
        symbols = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append({"name": node.name, "kind": type(node).__name__, "line": node.lineno})
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or "")
        return {"path": str(path), "symbols": sorted(symbols, key=lambda x: x["line"]), "imports": sorted(set(imports)), "lines": source.count("\n") + 1}

