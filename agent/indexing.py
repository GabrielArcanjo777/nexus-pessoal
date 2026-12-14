from __future__ import annotations

import re
from pathlib import Path


PATTERNS = {
    ".py": [("class", r"^\s*class\s+(\w+)"), ("function", r"^\s*(?:async\s+)?def\s+(\w+)")],
    ".java": [("class", r"\b(?:class|interface|enum)\s+(\w+)"), ("method", r"\b(?:public|private|protected|static|final|synchronized|abstract|native|\s)+[\w<>\[\], ?]+\s+(\w+)\s*\(")],
    ".cs": [("class", r"\b(?:class|interface|record|enum|struct)\s+(\w+)"), ("method", r"\b(?:public|private|protected|internal|static|virtual|override|async|sealed|\s)+[\w<>\[\], ?]+\s+(\w+)\s*\(")],
    ".js": [("class", r"\bclass\s+(\w+)"), ("function", r"\bfunction\s+(\w+)"), ("function", r"\b(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(")],
    ".ts": [("class", r"\b(?:class|interface|type|enum)\s+(\w+)"), ("function", r"\bfunction\s+(\w+)"), ("function", r"\b(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\(")],
}


class MultiLanguageIndexer:
    """Zero-dependency fallback indexer; uses Tree-sitter when supplied later."""

    def analyze(self, path: str | Path) -> dict:
        path = Path(path)
        source = path.read_text(encoding="utf-8", errors="replace")
        tree_sitter = self._tree_sitter(source, path.suffix.lower())
        if tree_sitter is not None:
            return {"path": str(path), "language": path.suffix.lstrip("."), "symbols": tree_sitter, "imports": [], "lines": source.count("\n") + 1, "engine": "tree-sitter"}
        patterns = PATTERNS.get(path.suffix.lower(), [])
        symbols = []
        for line_number, line in enumerate(source.splitlines(), 1):
            for kind, pattern in patterns:
                match = re.search(pattern, line)
                if match:
                    symbols.append({"name": match.group(1), "kind": kind, "line": line_number})
        imports = [line.strip() for line in source.splitlines() if re.match(r"\s*(import|from|using|package|require\s*\()", line)]
        return {"path": str(path), "language": path.suffix.lstrip("."), "symbols": symbols, "imports": imports, "lines": source.count("\n") + 1, "engine": "builtin"}

    def index_tree(self, root: str | Path) -> list[dict]:
        root = Path(root)
        return [self.analyze(path) for path in root.rglob("*") if path.is_file() and path.suffix.lower() in PATTERNS and ".git" not in path.parts]

    @staticmethod
    def _tree_sitter(source: str, suffix: str) -> list[dict] | None:
        languages = {".py": "python", ".java": "java", ".cs": "c_sharp", ".js": "javascript", ".ts": "typescript"}
        try:
            from tree_sitter_language_pack import get_parser
        except ImportError:
            return None
        parser = get_parser(languages[suffix])
        tree = parser.parse(source.encode())
        accepted = {"class_definition":"class", "function_definition":"function", "class_declaration":"class", "method_declaration":"method", "interface_declaration":"interface", "function_declaration":"function"}
        symbols, stack = [], [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in accepted:
                name = node.child_by_field_name("name")
                if name:
                    symbols.append({"name": source.encode()[name.start_byte:name.end_byte].decode(), "kind": accepted[node.type], "line": node.start_point[0] + 1})
            stack.extend(reversed(node.children))
        return symbols
