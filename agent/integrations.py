from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


class RestClient:
    def __init__(self, base_url: str, headers: dict[str, str] | None = None, timeout: int = 30, allow_writes: bool = False):
        self.base_url, self.headers, self.timeout, self.allow_writes = base_url.rstrip("/"), headers or {}, timeout, allow_writes

    def request(self, method: str, path: str, payload: dict | None = None) -> Any:
        method = method.upper()
        if method not in {"GET", "HEAD", "OPTIONS"} and not self.allow_writes:
            raise PermissionError("Operações externas de escrita estão desativadas")
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Accept": "application/json", **self.headers}
        if data:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.base_url}/{path.lstrip('/')}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            body = response.read()
            return json.loads(body) if body else None


class GitHubAdapter:
    def __init__(self, token: str | None = None, base_url: str = "https://api.github.com", allow_writes: bool = False):
        token = token or os.environ.get("GITHUB_TOKEN")
        headers = {"User-Agent": "context-compiler-agent", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = RestClient(base_url, headers, allow_writes=allow_writes)

    def issues(self, repository: str) -> list[dict]:
        return self.client.request("GET", f"repos/{repository}/issues")

    def create_issue(self, repository: str, title: str, body: str = "") -> dict:
        return self.client.request("POST", f"repos/{repository}/issues", {"title": title, "body": body})

    def pull_requests(self, repository: str) -> list[dict]:
        return self.client.request("GET", f"repos/{repository}/pulls")

    def commits(self, repository: str, branch: str | None = None) -> list[dict]:
        suffix = "?" + urllib.parse.urlencode({"sha": branch}) if branch else ""
        return self.client.request("GET", f"repos/{repository}/commits{suffix}")

    def branches(self, repository: str) -> list[dict]:
        return self.client.request("GET", f"repos/{repository}/branches")

    def comment_issue(self, repository: str, issue_number: int, body: str) -> dict:
        return self.client.request("POST", f"repos/{repository}/issues/{issue_number}/comments", {"body": body})


@dataclass(slots=True)
class PKCEChallenge:
    verifier: str
    challenge: str
    state: str


class OAuthPKCE:
    @staticmethod
    def challenge() -> PKCEChallenge:
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        return PKCEChallenge(verifier, challenge, secrets.token_urlsafe(24))

    @staticmethod
    def authorization_url(endpoint: str, client_id: str, redirect_uri: str, scopes: list[str], pkce: PKCEChallenge) -> str:
        query = urllib.parse.urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": " ".join(scopes), "state": pkce.state, "code_challenge": pkce.challenge, "code_challenge_method": "S256"})
        return f"{endpoint}?{query}"

    @staticmethod
    def exchange(token_endpoint: str, client_id: str, redirect_uri: str, code: str, verifier: str, timeout: int = 30) -> dict:
        data = urllib.parse.urlencode({"grant_type": "authorization_code", "client_id": client_id, "redirect_uri": redirect_uri, "code": code, "code_verifier": verifier}).encode()
        request = urllib.request.Request(token_endpoint, data=data, headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())


class SecretStore:
    """Environment-backed secrets: values never enter SQLite or the event log."""

    def get(self, name: str) -> str | None:
        return os.environ.get(name)

    def require(self, name: str) -> str:
        value = self.get(name)
        if not value:
            raise KeyError(f"Segredo ausente: {name}")
        return value
