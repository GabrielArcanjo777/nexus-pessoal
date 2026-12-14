"""Importers for local AI history: Claude Code, Codex/OpenAI, ChatGPT and Claude.ai exports, legacy ContextForge DBs.

Every importer only reads local files. Candidates are staged for human review; nothing is consolidated automatically.
"""

from .base import Candidate, ProjectResolver, classify, signals
from .pipeline import ImportPipeline
from .sources import candidates_for, detect

__all__ = ["Candidate", "ProjectResolver", "ImportPipeline", "candidates_for", "detect", "classify", "signals"]
