from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Iterator

from .base import Candidate, ProjectResolver, age_days, classify, iso, reliability_for, signals

NOISE_PREFIXES = ("<command-", "<local-command", "<system-reminder", "caveat:", "[request interrupted", "<environment_context", "<user_instructions",
                  "# agents.md", "<permissions", "<turn_aborted", "<user_shell_command", "<task-notification", "<pasted_content", "this session is being continued")
MAX_LINE = 360
MIN_LINE = 25


def _useful_lines(text: str, limit: int) -> Iterator[str]:
    """Yields short, signal-bearing lines from a user message; skips pasted logs and code."""
    emitted = 0
    in_code = False
    for raw in re.split(r"(?:\r?\n)+|(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])", text):
        line = raw.strip().lstrip("-*•> ").strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not (MIN_LINE <= len(line) <= MAX_LINE):
            continue
        symbols = sum(1 for char in line if not char.isalnum() and not char.isspace())
        if symbols / max(1, len(line)) > 0.18 or line.count("\\") > 2 or line.count("/") > 4:
            continue
        if not signals(line) & {"decision", "requirement", "pending", "done"}:
            continue
        yield line
        emitted += 1
        if emitted >= limit:
            return


def _is_noise(text: str) -> bool:
    head = text.lstrip()[:60].casefold()
    return any(head.startswith(prefix) for prefix in NOISE_PREFIXES)


def _state_reliability(kind: str, date: str | None, default: str) -> str:
    days = age_days(date)
    if kind == "state" and days is not None and days > 45:
        return "outdated"
    return default


# ----------------------------------------------------------------------------- Claude Code memory notes

def claude_memory_notes(root: Path, resolver: ProjectResolver) -> Iterator[Candidate]:
    for path in sorted(root.glob("*/memory/*.md")):
        if path.name.upper() == "MEMORY.MD":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        front, body = "", text
        if text.startswith("---"):
            end = text.find("\n---", 3)
            if end != -1:
                front, body = text[3:end], text[end + 4:].strip()
        name = re.search(r"(?m)^name:\s*(.+)$", front)
        description = re.search(r"(?m)^description:\s*\"?(.+?)\"?\s*$", front)
        note_type = re.search(r"(?m)^\s*type:\s*(\w+)", front)
        modified = re.search(r"(?m)^\s*modified:\s*(\S+)", front)
        date = iso(modified.group(1)) if modified else iso(path.stat().st_mtime)
        title = name.group(1).strip() if name else path.stem
        summary = description.group(1).strip() if description else ""
        folder = path.parent.parent.name
        project = resolver.resolve(folder, title, summary, body[:3000])
        kind = {"feedback": "preference", "user": "preference", "reference": "fact"}.get(note_type.group(1) if note_type else "", "fact")
        reliability = reliability_for(summary + " " + body[:600])
        ref = f"{path}"
        yield Candidate("claude_code_memory", ref, title, (summary + "\n\n" + body)[:2400].strip(), kind=kind, project=project if kind != "preference" or project else None,
                        source_date=date, reliability=_state_reliability("state" if "estado" in title else kind, date, reliability), confidence=0.75,
                        tags=["claude-code", "memory-note"], extra={"note_type": note_type.group(1) if note_type else None, "folder": folder})
        for line in list(_useful_lines(body, 8)):
            line_kind, status = classify(line)
            if line_kind == "fact":
                continue
            yield Candidate("claude_code_memory", f"{ref}#line", line[:120], line, kind=line_kind, project=project, source_date=date,
                            reliability=_state_reliability(line_kind, date, reliability_for(line)), confidence=0.65, status_hint=status, tags=["claude-code", "extracted"], extra={"note": title})


# ----------------------------------------------------------------------------- Claude Code transcripts (JSONL)

def claude_code_transcripts(root: Path, resolver: ProjectResolver, per_session: int = 12) -> Iterator[Candidate]:
    for path in sorted(root.glob("*/*.jsonl")):
        folder = path.parent.name
        emitted = 0
        session_title = ""
        try:
            stream = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with stream:
            for number, raw in enumerate(stream, 1):
                if emitted >= per_session:
                    break
                if '"custom-title"' in raw[:60]:
                    try:
                        session_title = json.loads(raw).get("customTitle") or ""
                    except json.JSONDecodeError:
                        pass
                    continue
                if '"type":"user"' not in raw and '"type": "user"' not in raw:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "user" or event.get("isMeta") or event.get("isSidechain"):
                    continue
                content = event.get("message", {}).get("content")
                if isinstance(content, list):
                    if any(isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
                        continue
                    content = "\n".join(part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text")
                if not isinstance(content, str) or _is_noise(content):
                    continue
                date = iso(event.get("timestamp"))
                project = resolver.resolve(event.get("cwd") or folder, session_title, content[:1500])
                for line in _useful_lines(content, 4):
                    kind, status = classify(line, "requirement")
                    yield Candidate("claude_code_transcript", f"{path}:{number}", line[:120], line, kind=kind, project=project, source_date=date,
                                    reliability=_state_reliability(kind, date, reliability_for(line)), confidence=0.55, status_hint=status,
                                    tags=["claude-code", "transcript", "user-statement"], extra={"session": event.get("sessionId"), "title": session_title, "cwd": event.get("cwd")})
                    emitted += 1


# ----------------------------------------------------------------------------- Codex (OpenAI) rollouts

def codex_sessions(root: Path, resolver: ProjectResolver, per_session: int = 12) -> Iterator[Candidate]:
    titles = {}
    index = root / "session_index.jsonl"
    if index.exists():
        for raw in index.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                item = json.loads(raw)
                titles[item["id"]] = item.get("thread_name")
            except (json.JSONDecodeError, KeyError):
                continue
    for path in sorted((root / "sessions").rglob("*.jsonl")) + sorted((root / "archived_sessions").rglob("*.jsonl")):
        cwd, session_id, emitted = None, None, 0
        with path.open(encoding="utf-8", errors="replace") as stream:
            for number, raw in enumerate(stream, 1):
                if emitted >= per_session:
                    break
                if '"session_meta"' not in raw[:200] and '"role":"user"' not in raw and '"role": "user"' not in raw:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                payload = event.get("payload") or {}
                if event.get("type") == "session_meta":
                    cwd, session_id = payload.get("cwd"), payload.get("id")
                    continue
                if event.get("type") != "response_item" or payload.get("type") != "message" or payload.get("role") != "user":
                    continue
                text = "\n".join(part.get("text", "") for part in payload.get("content") or [] if isinstance(part, dict))
                if _is_noise(text):
                    continue
                title = titles.get(session_id or "", "")
                project = resolver.resolve(cwd, title or "", text[:1500])
                date = iso(event.get("timestamp"))
                for line in _useful_lines(text, 4):
                    kind, status = classify(line, "requirement")
                    yield Candidate("codex_session", f"{path}:{number}", line[:120], line, kind=kind, project=project, source_date=date,
                                    reliability=_state_reliability(kind, date, reliability_for(line)), confidence=0.55, status_hint=status,
                                    tags=["codex", "openai", "transcript", "user-statement"], extra={"session": session_id, "thread": title, "cwd": cwd})
                    emitted += 1


# ----------------------------------------------------------------------------- ChatGPT memory-transfer text

def chatgpt_transfer_text(path: Path, resolver: ProjectResolver) -> Iterator[Candidate]:
    text = path.read_text(encoding="utf-8", errors="replace")
    date_match = re.search(r"Data:\s*(\d{1,2}/\d{1,2}/\d{4})", text)
    date = iso(date_match.group(1)) if date_match else None
    parts = re.split(r"(?m)^=+\s*$", text)
    heading = None
    for part in parts:
        chunk = part.strip()
        head = re.match(r"^(\d+)\.\s+(.+)$", chunk)
        if head and "\n" not in chunk:
            heading = head.group(2).strip()
            continue
        if not heading or not chunk:
            continue
        project = resolver.resolve(None, heading, chunk[:2000])
        yield Candidate("chatgpt_transfer", f"{path}#{heading}", heading.title()[:120], chunk[:2400], kind="fact", project=project, source_date=date,
                        reliability=reliability_for(chunk[:400]), confidence=0.7, tags=["chatgpt", "transfer"], extra={"section": heading})
        for line in _useful_lines(chunk, 10):
            kind, status = classify(line, "requirement")
            if kind == "fact":
                continue
            yield Candidate("chatgpt_transfer", f"{path}#{heading}", line[:120], line, kind=kind, project=project, source_date=date,
                            reliability=_state_reliability(kind, date, reliability_for(line)), confidence=0.65, status_hint=status, tags=["chatgpt", "transfer", "extracted"], extra={"section": heading})
        heading = None


# ----------------------------------------------------------------------------- official exports (ChatGPT and Claude.ai)

def _load_json(path: Path):
    # A exportação oficial do ChatGPT/Claude chega como ZIP com `conversations.json`
    # dentro. Ler direto do arquivo evita extrair cópias do conteúdo do usuário.
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            nomes = [nome for nome in archive.namelist() if nome.endswith("conversations.json")]
            if not nomes:
                nomes = [nome for nome in archive.namelist() if nome.endswith(".json")]
            if not nomes:
                raise ValueError("ZIP de exportação sem arquivo JSON de conversas.")
            with archive.open(nomes[0]) as stream:
                texto = io.TextIOWrapper(stream, encoding="utf-8", errors="replace").read()
        return json.loads(texto)
    return json.loads(path.read_text(encoding="utf-8", errors="replace"))


def chatgpt_export(path: Path, resolver: ProjectResolver, per_conversation: int = 10) -> Iterator[Candidate]:
    """ChatGPT 'Export data' → conversations.json (list of conversations with a `mapping` tree)."""
    for conversation in _load_json(path):
        title = conversation.get("title") or "Sem título"
        emitted = 0
        nodes = sorted((node for node in (conversation.get("mapping") or {}).values() if node.get("message")), key=lambda node: node["message"].get("create_time") or 0)
        for node in nodes:
            message = node["message"]
            if (message.get("author") or {}).get("role") != "user":
                continue
            content = message.get("content") or {}
            text = "\n".join(part for part in content.get("parts") or [] if isinstance(part, str))
            date = iso(message.get("create_time") or conversation.get("create_time"))
            project = resolver.resolve(None, title, text[:1500])
            for line in _useful_lines(text, 4):
                kind, status = classify(line, "requirement")
                yield Candidate("chatgpt_export", f"{path}#{conversation.get('id') or conversation.get('conversation_id')}", line[:120], line, kind=kind, project=project,
                                source_date=date, reliability=_state_reliability(kind, date, reliability_for(line)), confidence=0.55, status_hint=status,
                                tags=["chatgpt", "export"], extra={"conversation": title})
                emitted += 1
            if emitted >= per_conversation:
                break


def claude_export(path: Path, resolver: ProjectResolver, per_conversation: int = 10) -> Iterator[Candidate]:
    """Claude.ai 'Export data' → conversations.json (list with `chat_messages`)."""
    for conversation in _load_json(path):
        title = conversation.get("name") or "Sem título"
        emitted = 0
        for message in conversation.get("chat_messages") or []:
            if message.get("sender") != "human":
                continue
            text = message.get("text") or "\n".join(part.get("text", "") for part in message.get("content") or [] if isinstance(part, dict))
            date = iso(message.get("created_at") or conversation.get("created_at"))
            project = resolver.resolve(None, title, text[:1500])
            for line in _useful_lines(text, 4):
                kind, status = classify(line, "requirement")
                yield Candidate("claude_export", f"{path}#{conversation.get('uuid')}", line[:120], line, kind=kind, project=project, source_date=date,
                                reliability=_state_reliability(kind, date, reliability_for(line)), confidence=0.55, status_hint=status,
                                tags=["claude-ai", "export"], extra={"conversation": title})
                emitted += 1
            if emitted >= per_conversation:
                break


# ----------------------------------------------------------------------------- legacy ContextForge databases

def contextforge_db(path: Path, resolver: ProjectResolver, project: str | None = None) -> Iterator[Candidate]:
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT * FROM entities ORDER BY updated_at").fetchall()
    finally:
        connection.close()
    mapping = {"decision": "decision", "fact": "fact", "bug": "task", "task": "task", "checkpoint": "state"}
    for row in rows:
        kind = mapping.get(row["kind"])
        if kind is None:
            continue
        body = row["body"] or ""
        if row["kind"] == "checkpoint":
            try:
                meta = json.loads(row["metadata"])
                body = f"{row['title']}. Próxima ação: {meta.get('next_action', '-')}. Tarefa: {meta.get('current_task', '-')}"
            except (json.JSONDecodeError, TypeError):
                pass
        date = iso(row["updated_at"])
        status = "done" if row["status"] in {"completed", "resolved"} else ("pending" if kind == "task" else None)
        target = project or resolver.resolve(str(path), row["title"], body[:800])
        yield Candidate("contextforge_legacy", f"{path}#{row['id']}", row["title"][:120], body[:2000] or row["title"], kind=kind, project=target,
                        source_date=date, reliability=_state_reliability(kind, date, "historical"), confidence=0.7, status_hint=status,
                        tags=["contextforge", "legacy"], extra={"legacy_id": row["id"], "legacy_kind": row["kind"], "legacy_status": row["status"]})


# ----------------------------------------------------------------------------- detection

def detect(path: Path) -> str | None:
    if not path.exists():
        return None
    if path.is_dir():
        if (path / "session_index.jsonl").exists() or (path / "sessions").is_dir() and (path / "config.toml").exists():
            return "codex"
        if any(path.glob("*/memory/*.md")) or any(path.glob("*/*.jsonl")):
            return "claude_code"
        if (path / "conversations.json").exists():
            return detect(path / "conversations.json")
        return None
    if path.suffix == ".db":
        return "contextforge_db"
    if path.suffix == ".txt":
        return "chatgpt_transfer"
    if path.suffix.lower() == ".zip":
        if not zipfile.is_zipfile(path):
            return None
        with zipfile.ZipFile(path) as archive:
            alvos = [nome for nome in archive.namelist() if nome.endswith(".json")]
            for nome in alvos[:5]:
                with archive.open(nome) as stream:
                    head = stream.read(20000).decode("utf-8", "replace")
                if '"mapping"' in head:
                    return "chatgpt_export"
                if '"chat_messages"' in head:
                    return "claude_export"
        return None
    if path.name.endswith(".json"):
        with path.open(encoding="utf-8", errors="replace") as stream:
            head = stream.read(20000)
        if '"mapping"' in head:
            return "chatgpt_export"
        if '"chat_messages"' in head:
            return "claude_export"
    return None


def candidates_for(source_type: str, path: Path, resolver: ProjectResolver, project: str | None = None, transcripts: bool = True) -> Iterator[Candidate]:
    if source_type == "claude_code":
        yield from claude_memory_notes(path, resolver)
        if transcripts:
            yield from claude_code_transcripts(path, resolver)
    elif source_type == "codex":
        yield from codex_sessions(path, resolver)
    elif source_type == "chatgpt_transfer":
        yield from chatgpt_transfer_text(path, resolver)
    elif source_type == "chatgpt_export":
        yield from chatgpt_export(path, resolver)
    elif source_type == "claude_export":
        yield from claude_export(path, resolver)
    elif source_type == "contextforge_db":
        yield from contextforge_db(path, resolver, project)
    else:
        raise ValueError(f"Formato não suportado: {source_type}")
