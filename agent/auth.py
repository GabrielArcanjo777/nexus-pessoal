"""Isolated, persistent authentication service for NEXUS.

The service owns its SQLite database; it does not alter the ContextForge storage.
Callers integrate it with ``BaseHTTPRequestHandler`` through ``dispatch`` or use
its methods directly. Only hashes of bearer and one-time tokens are persisted.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

try:
    from argon2 import PasswordHasher
    from argon2.exceptions import Argon2Error, InvalidHashError, VerificationError, VerifyMismatchError
    from argon2.low_level import Type
except ImportError:  # A secure, explicitly versioned fallback for minimal installations.
    PasswordHasher = None  # type: ignore[assignment,misc]
    Type = None  # type: ignore[assignment,misc]

    class Argon2Error(Exception):
        pass

    class InvalidHashError(Argon2Error):
        pass

    class VerificationError(Argon2Error):
        pass

    class VerifyMismatchError(Argon2Error):
        pass


SCHEMA_VERSION = 1
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 1024
PBKDF2_ITERATIONS = 600_000
SESSION_COOKIE = "nexus_session"
_DELIVERY_PURPOSES = {"verify_email", "password_reset"}
_MEMBER_ROLES = {"owner", "admin", "member", "viewer"}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


class AuthError(Exception):
    """Base exception whose message is safe to return to an API client."""

    code = "auth_error"
    http_status = 400


class ValidationError(AuthError):
    code = "validation_error"


class AuthenticationError(AuthError):
    code = "authentication_failed"
    http_status = 401


class PermissionDeniedError(AuthError):
    code = "permission_denied"
    http_status = 403


class TokenError(AuthError):
    code = "invalid_token"


class DeliveryError(AuthError):
    code = "delivery_failed"
    http_status = 503


class RateLimitError(AuthError):
    code = "rate_limited"
    http_status = 429

    def __init__(self, message: str = "Muitas tentativas. Aguarde antes de tentar novamente.", *, retry_after: int = 1):
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    org_id: str
    email: str
    roles: tuple[str, ...]
    session_id: str
    csrf_token: str


@dataclass(frozen=True, slots=True)
class AuthSession:
    """A newly issued session. The opaque token must only go to its cookie."""

    token: str
    principal: Principal
    expires_at: int
    idle_expires_at: int


@dataclass(slots=True)
class AuthResponse:
    status: int
    payload: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)


DeliveryCallback = Callable[[str, str, str], None]
Clock = Callable[[], float]


class AuthService:
    """Real account, organization and session authentication backed by SQLite.

    ``delivery`` is called as ``delivery(purpose, recipient_email, token)`` after
    the issuing transaction commits. ``purpose`` is ``verify_email`` or
    ``password_reset``. Production construction requires this callback. Tokens
    appear in returned status dictionaries only when ``development=True``.

    A custom ``password_hasher`` is supported for isolated tests. The default is
    Argon2id with argon2-cffi's 64 MiB, three-iteration profile. PBKDF2-SHA256 is
    used only when argon2 is not importable; it never silently replaces Argon2.
    """

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        development: bool = False,
        delivery: DeliveryCallback | None = None,
        clock: Clock = time.time,
        session_ttl: int = 7 * 24 * 3600,
        idle_ttl: int = 3600,
        verification_ttl: int = 24 * 3600,
        reset_ttl: int = 3600,
        rate_limit_attempts: int = 5,
        rate_limit_window: int = 15 * 60,
        rate_limit_lockout: int = 15 * 60,
        cookie_name: str = SESSION_COOKIE,
        password_hasher: Any = None,
        open_registration: bool = True,
        secure_cookie: bool | None = None,
    ) -> None:
        if not development and delivery is None:
            raise ValueError("Produção exige um callback de entrega de tokens.")
        if delivery is not None and not callable(delivery):
            raise TypeError("delivery deve ser chamável.")
        for name, value in (
            ("session_ttl", session_ttl),
            ("idle_ttl", idle_ttl),
            ("verification_ttl", verification_ttl),
            ("reset_ttl", reset_ttl),
            ("rate_limit_attempts", rate_limit_attempts),
            ("rate_limit_window", rate_limit_window),
            ("rate_limit_lockout", rate_limit_lockout),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} deve ser um inteiro positivo.")
        if not _COOKIE_NAME_RE.fullmatch(cookie_name):
            raise ValueError("Nome de cookie inválido.")

        self.db_path = str(db_path)
        self.development = bool(development)
        self.delivery = delivery
        self.clock = clock
        self.session_ttl = session_ttl
        self.idle_ttl = idle_ttl
        self.verification_ttl = verification_ttl
        self.reset_ttl = reset_ttl
        self.rate_limit_attempts = rate_limit_attempts
        self.rate_limit_window = rate_limit_window
        self.rate_limit_lockout = rate_limit_lockout
        self.cookie_name = cookie_name
        # Instância auto-hospedada: com cadastro fechado, contas só entram pelo
        # bootstrap do dono (CLI) ou por convite de owner/admin da organização.
        self.open_registration = bool(open_registration)
        # `Secure` acompanha o transporte (HTTPS atrás do proxy), não o modo de desenvolvimento.
        self.secure_cookie = (not self.development) if secure_cookie is None else bool(secure_cookie)
        self._lock = threading.RLock()
        self._closed = False

        if password_hasher is not None:
            if PasswordHasher is None:
                raise RuntimeError("Um hasher customizado foi fornecido, mas argon2 não está disponível.")
            hasher_type = getattr(password_hasher, "type", Type.ID)
            if hasher_type != Type.ID:
                raise ValueError("Somente Argon2id é aceito para senhas.")
            self._hasher = password_hasher
        elif PasswordHasher is not None:
            self._hasher = PasswordHasher(
                time_cost=3,
                memory_cost=65536,
                parallelism=4,
                hash_len=32,
                salt_len=16,
                type=Type.ID,
            )
        else:
            self._hasher = None

        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = FULL")
        self._initialize_schema()
        # Work factor on unknown accounts is comparable to a real verification.
        self._dummy_password_hash = self._hash_password("dummy-password-for-timing-only")

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    def __enter__(self) -> AuthService:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise RuntimeError("Serviço de autenticação encerrado.")
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def _initialize_schema(self) -> None:
        with self._lock:
            current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                self._conn.close()
                self._closed = True
                raise RuntimeError("Banco de autenticação usa uma versão de schema mais recente.")
            if current == SCHEMA_VERSION:
                return
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations ("
                    "version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)"
                )
                self._create_schema_v1(self._conn)
                self._conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (1, self._now()),
                )
                self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    @staticmethod
    def _create_schema_v1(conn: sqlite3.Connection) -> None:
        statements = (
            """CREATE TABLE users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0 CHECK(is_admin IN (0, 1)),
                email_verified_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )""",
            """CREATE TABLE organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                created_by TEXT NOT NULL REFERENCES users(id),
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )""",
            """CREATE TABLE memberships (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                org_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('owner', 'admin', 'member', 'viewer')),
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(user_id, org_id)
            )""",
            """CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                org_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked_at INTEGER,
                replaced_by TEXT REFERENCES sessions(id),
                ip_address TEXT,
                user_agent TEXT,
                FOREIGN KEY(user_id, org_id) REFERENCES memberships(user_id, org_id)
            )""",
            "CREATE INDEX sessions_user_active ON sessions(user_id, revoked_at, expires_at)",
            """CREATE TABLE one_time_tokens (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL CHECK(purpose IN ('verify_email', 'password_reset')),
                token_hash TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                used_at INTEGER
            )""",
            "CREATE INDEX one_time_tokens_user_purpose ON one_time_tokens(user_id, purpose, used_at)",
            """CREATE TABLE rate_limits (
                action TEXT NOT NULL,
                subject TEXT NOT NULL,
                window_started_at INTEGER NOT NULL,
                attempts INTEGER NOT NULL CHECK(attempts >= 0),
                locked_until INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(action, subject)
            )""",
        )
        for statement in statements:
            conn.execute(statement)

    def _now(self) -> int:
        return int(self.clock())

    @staticmethod
    def _id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex}"

    @staticmethod
    def _opaque_token() -> str:
        return secrets.token_urlsafe(32)

    @staticmethod
    def _token_hash(token: str, purpose: str) -> str:
        return hashlib.sha256(f"nexus-auth-{purpose}-v1\0{token}".encode("utf-8")).hexdigest()

    @staticmethod
    def _csrf_token(session_token: str, session_id: str) -> str:
        digest = hmac.new(
            session_token.encode("ascii"),
            f"nexus-auth-csrf-v1\0{session_id}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    @staticmethod
    def _normalize_email(email: str) -> str:
        if not isinstance(email, str):
            raise ValidationError("Informe um email válido.")
        normalized = unicodedata.normalize("NFKC", email).strip().casefold()
        if len(normalized) > 254 or not _EMAIL_RE.fullmatch(normalized):
            raise ValidationError("Informe um email válido.")
        local, domain = normalized.rsplit("@", 1)
        if not local or not domain or any(ord(char) < 33 for char in normalized):
            raise ValidationError("Informe um email válido.")
        try:
            ascii_domain = domain.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValidationError("Informe um email válido.") from exc
        if len(ascii_domain) > 253 or any(not label for label in ascii_domain.split(".")):
            raise ValidationError("Informe um email válido.")
        return f"{local}@{ascii_domain}"

    @staticmethod
    def _clean_name(value: str, label: str, *, maximum: int = 120) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"Informe {label}.")
        cleaned = " ".join(value.split())
        if not cleaned or len(cleaned) > maximum or any(ord(char) < 32 for char in cleaned):
            raise ValidationError(f"{label.capitalize()} deve ter entre 1 e {maximum} caracteres.")
        return cleaned

    @staticmethod
    def _validate_password(password: str) -> None:
        if not isinstance(password, str) or not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
            raise ValidationError(
                f"A senha deve ter entre {PASSWORD_MIN_LENGTH} e {PASSWORD_MAX_LENGTH} caracteres."
            )
        if "\x00" in password:
            raise ValidationError("A senha contém um caractere inválido.")

    @staticmethod
    def _normalize_ip(ip: str | None) -> str | None:
        if not ip:
            return None
        try:
            return ipaddress.ip_address(str(ip).strip()).compressed
        except ValueError:
            return "invalid"

    @staticmethod
    def _org_slug(name: str) -> str:
        folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
        base = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[: sixty_four()] or "organizacao"
        return f"{base}-{secrets.token_hex(4)}"

    def _hash_password(self, password: str) -> str:
        if self._hasher is not None:
            return str(self._hasher.hash(password))
        salt = secrets.token_bytes(16)
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
        return "pbkdf2-sha256${}${}${}".format(
            PBKDF2_ITERATIONS,
            base64.urlsafe_b64encode(salt).rstrip(b"=").decode("ascii"),
            base64.urlsafe_b64encode(derived).rstrip(b"=").decode("ascii"),
        )

    def _verify_password(self, stored_hash: str, password: str) -> tuple[bool, str | None]:
        if stored_hash.startswith("$argon2id$"):
            if self._hasher is None:
                return False, None
            try:
                self._hasher.verify(stored_hash, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError, Argon2Error, TypeError, ValueError):
                return False, None
            replacement = self._hash_password(password) if self._hasher.check_needs_rehash(stored_hash) else None
            return True, replacement
        if stored_hash.startswith("pbkdf2-sha256$"):
            try:
                _, iterations_text, salt_text, digest_text = stored_hash.split("$", 3)
                iterations = int(iterations_text)
                if not 100_000 <= iterations <= 10_000_000:
                    return False, None
                salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
                expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
                actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
            except (ValueError, TypeError):
                return False, None
            valid = hmac.compare_digest(actual, expected)
            return valid, self._hash_password(password) if valid and self._hasher is not None else None
        return False, None

    @staticmethod
    def _account_subject(email: str) -> str:
        return "account:" + hashlib.sha256(email.encode("utf-8")).hexdigest()

    @staticmethod
    def _ip_subject(ip: str | None) -> str | None:
        return f"ip:{ip}" if ip else None

    def _check_rate_limits(self, conn: sqlite3.Connection, action: str, subjects: list[str], now: int) -> None:
        for subject in subjects:
            row = conn.execute(
                "SELECT locked_until FROM rate_limits WHERE action = ? AND subject = ?",
                (action, subject),
            ).fetchone()
            if row and int(row["locked_until"]) > now:
                raise RateLimitError(retry_after=int(row["locked_until"]) - now)

    def _record_failure(self, action: str, subjects: list[str], now: int) -> None:
        with self._transaction() as conn:
            self._record_failure_conn(conn, action, subjects, now)

    def _record_failure_conn(
        self, conn: sqlite3.Connection, action: str, subjects: list[str], now: int
    ) -> None:
        for subject in subjects:
            row = conn.execute(
                "SELECT window_started_at, attempts FROM rate_limits WHERE action = ? AND subject = ?",
                (action, subject),
            ).fetchone()
            if row is None or now - int(row["window_started_at"]) >= self.rate_limit_window:
                started, attempts = now, 1
            else:
                started, attempts = int(row["window_started_at"]), int(row["attempts"]) + 1
            locked_until = now + self.rate_limit_lockout if attempts >= self.rate_limit_attempts else 0
            conn.execute(
                """INSERT INTO rate_limits(
                    action, subject, window_started_at, attempts, locked_until, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(action, subject) DO UPDATE SET
                    window_started_at = excluded.window_started_at,
                    attempts = excluded.attempts,
                    locked_until = excluded.locked_until,
                    updated_at = excluded.updated_at""",
                (action, subject, started, attempts, locked_until, now),
            )

    @staticmethod
    def _clear_account_rate_limit(conn: sqlite3.Connection, action: str, account_subject: str) -> None:
        conn.execute("DELETE FROM rate_limits WHERE action = ? AND subject = ?", (action, account_subject))

    def _rate_subjects(self, email: str, ip: str | None) -> tuple[str, list[str]]:
        account = self._account_subject(email)
        subjects = [account]
        ip_subject = self._ip_subject(ip)
        if ip_subject:
            subjects.append(ip_subject)
        return account, subjects

    def _issue_one_time_token(
        self, conn: sqlite3.Connection, user_id: str, purpose: str, now: int
    ) -> tuple[str, int]:
        if purpose not in _DELIVERY_PURPOSES:
            raise ValueError("Finalidade de token inválida.")
        token = self._opaque_token()
        ttl = self.verification_ttl if purpose == "verify_email" else self.reset_ttl
        expires_at = now + ttl
        conn.execute(
            "UPDATE one_time_tokens SET used_at = ? WHERE user_id = ? AND purpose = ? AND used_at IS NULL",
            (now, user_id, purpose),
        )
        conn.execute(
            """INSERT INTO one_time_tokens(
                id, user_id, purpose, token_hash, created_at, expires_at, used_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL)""",
            (self._id("tok"), user_id, purpose, self._token_hash(token, purpose), now, expires_at),
        )
        return token, expires_at

    def _deliver(self, purpose: str, email: str, token: str) -> None:
        if self.delivery is None:
            return
        try:
            self.delivery(purpose, email, token)
        except Exception as exc:
            raise DeliveryError("Não foi possível entregar as instruções. Tente novamente.") from exc

    def _public_user_conn(self, conn: sqlite3.Connection, user_id: str) -> dict[str, Any] | None:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            return None
        organizations = conn.execute(
            """SELECT o.id, o.name, o.slug, m.role
               FROM memberships m JOIN organizations o ON o.id = m.org_id
              WHERE m.user_id = ? ORDER BY o.created_at, o.id""",
            (user_id,),
        ).fetchall()
        return {
            "id": user["id"],
            "email": user["email"],
            "display_name": user["display_name"],
            "email_verified": user["email_verified_at"] is not None,
            "is_admin": bool(user["is_admin"]),
            "created_at": user["created_at"],
            "updated_at": user["updated_at"],
            "organizations": [dict(row) for row in organizations],
        }

    def public_user(self, user: str | Principal) -> dict[str, Any] | None:
        """Return public account and membership data; never hashes or tokens."""

        user_id = user.user_id if isinstance(user, Principal) else str(user)
        with self._transaction() as conn:
            return self._public_user_conn(conn, user_id)

    def register(
        self,
        email: str,
        password: str,
        *,
        display_name: str,
        organization_name: str | None = None,
        ip: str | None = None,
    ) -> dict[str, Any]:
        if not self.open_registration:
            raise PermissionDeniedError(
                "Cadastro público desativado nesta instância. Peça um convite ao dono da organização.")
        email = self._normalize_email(email)
        self._validate_password(password)
        display_name = self._clean_name(display_name, "o nome")
        organization_name = self._clean_name(organization_name or f"Organização de {display_name}", "o nome da organização")
        ip = self._normalize_ip(ip)
        now = self._now()
        subjects = [subject for subject in (self._ip_subject(ip),) if subject]
        with self._transaction() as conn:
            self._check_rate_limits(conn, "register", subjects, now)
            if subjects:
                self._record_failure_conn(conn, "register", subjects, now)
            if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise ValidationError("Não foi possível cadastrar esse email.")
        password_hash = self._hash_password(password)
        try:
            with self._transaction() as conn:
                self._check_rate_limits(conn, "register", subjects, self._now())
                if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                    raise ValidationError("Não foi possível cadastrar esse email.")
                now = self._now()
                is_first = conn.execute("SELECT NOT EXISTS(SELECT 1 FROM users)").fetchone()[0]
                user_id = self._id("usr")
                org_id = self._id("org")
                conn.execute(
                    """INSERT INTO users(
                        id, email, display_name, password_hash, is_admin,
                        email_verified_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)""",
                    (user_id, email, display_name, password_hash, int(bool(is_first)), now, now),
                )
                conn.execute(
                    """INSERT INTO organizations(id, name, slug, created_by, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (org_id, organization_name, self._org_slug(organization_name), user_id, now, now),
                )
                conn.execute(
                    """INSERT INTO memberships(user_id, org_id, role, created_at, updated_at)
                       VALUES (?, ?, 'owner', ?, ?)""",
                    (user_id, org_id, now, now),
                )
                token, expires_at = self._issue_one_time_token(conn, user_id, "verify_email", now)
                public = self._public_user_conn(conn, user_id)
        except sqlite3.IntegrityError:
            raise ValidationError("Não foi possível cadastrar esse email.") from None
        self._deliver("verify_email", email, token)
        result: dict[str, Any] = {
            "status": "verification_required",
            "message": "Cadastro criado. Verifique seu email para ativar a conta.",
            "user": public,
            "verification_expires_at": expires_at,
        }
        if self.development:
            result["verification_token"] = token
        return result

    def user_count(self) -> int:
        with self._transaction() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def bootstrap_owner(
        self,
        email: str,
        password: str,
        *,
        display_name: str,
        organization_name: str | None = None,
    ) -> dict[str, Any]:
        """Cria o primeiro dono, já verificado. Só funciona com o banco de contas vazio.

        É uma ação local de quem opera a instância (CLI), não uma rota HTTP: por isso
        dispensa a verificação de email, que exigiria um canal de entrega configurado.
        """
        email = self._normalize_email(email)
        self._validate_password(password)
        display_name = self._clean_name(display_name, "o nome")
        organization_name = self._clean_name(organization_name or "Organização NEXUS", "o nome da organização")
        password_hash = self._hash_password(password)
        with self._transaction() as conn:
            if conn.execute("SELECT EXISTS(SELECT 1 FROM users)").fetchone()[0]:
                raise PermissionDeniedError("Já existe conta nesta instância; o dono só é criado uma vez.")
            now = self._now()
            user_id, org_id = self._id("usr"), self._id("org")
            conn.execute(
                """INSERT INTO users(id, email, display_name, password_hash, is_admin,
                       email_verified_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?)""",
                (user_id, email, display_name, password_hash, now, now, now),
            )
            conn.execute(
                "INSERT INTO organizations(id, name, slug, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (org_id, organization_name, self._org_slug(organization_name), user_id, now, now),
            )
            conn.execute(
                "INSERT INTO memberships(user_id, org_id, role, created_at, updated_at) VALUES (?, ?, 'owner', ?, ?)",
                (user_id, org_id, now, now),
            )
            public = self._public_user_conn(conn, user_id)
        return {"status": "created", "role": "owner", "org_id": org_id, "user": public}

    def add_member(
        self,
        actor: Principal,
        email: str,
        password: str,
        *,
        display_name: str,
        role: str = "member",
    ) -> dict[str, Any]:
        """Owner/admin cria uma conta verificada na PRÓPRIA organização."""
        if not isinstance(actor, Principal) or not ({"owner", "admin"} & set(actor.roles)):
            raise PermissionDeniedError("Só owner ou admin da organização adiciona membros.")
        if role not in _MEMBER_ROLES:
            raise ValidationError("Papel inválido: use owner, admin, member ou viewer.")
        if role == "owner" and "owner" not in actor.roles:
            raise PermissionDeniedError("Só um owner pode nomear outro owner.")
        email = self._normalize_email(email)
        self._validate_password(password)
        display_name = self._clean_name(display_name, "o nome")
        password_hash = self._hash_password(password)
        try:
            with self._transaction() as conn:
                if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                    raise ValidationError("Não foi possível criar a conta com esse email.")
                now = self._now()
                user_id = self._id("usr")
                conn.execute(
                    """INSERT INTO users(id, email, display_name, password_hash, is_admin,
                           email_verified_at, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 0, ?, ?, ?)""",
                    (user_id, email, display_name, password_hash, now, now, now),
                )
                conn.execute(
                    "INSERT INTO memberships(user_id, org_id, role, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, actor.org_id, role, now, now),
                )
                public = self._public_user_conn(conn, user_id)
        except sqlite3.IntegrityError:
            raise ValidationError("Não foi possível criar a conta com esse email.") from None
        return {"status": "created", "role": role, "org_id": actor.org_id, "user": public}

    def instance_org_id(self) -> str | None:
        """Organização dona desta instância: a do primeiro owner (modelo silo)."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT org_id FROM memberships WHERE role = 'owner' ORDER BY created_at, rowid LIMIT 1"
            ).fetchone()
        return row["org_id"] if row else None

    def operator_principal(self) -> Principal:
        """Identidade do operador local (CLI) agindo como o dono original da instância."""
        with self._transaction() as conn:
            row = conn.execute(
                """SELECT u.id, u.email, m.org_id FROM memberships m JOIN users u ON u.id = m.user_id
                    WHERE m.role = 'owner' ORDER BY m.created_at, m.rowid LIMIT 1""").fetchone()
        if row is None:
            raise PermissionDeniedError("Nenhum dono cadastrado. Rode `create-admin` primeiro.")
        return Principal(user_id=row["id"], org_id=row["org_id"], email=row["email"],
                         roles=("owner",), session_id="operator-cli", csrf_token="operator-cli")

    def admin_set_password(self, email: str, new_password: str) -> dict[str, Any]:
        """Redefinição local pelo operador: troca a senha e revoga todas as sessões da conta."""
        email = self._normalize_email(email)
        self._validate_password(new_password)
        password_hash = self._hash_password(new_password)
        with self._transaction() as conn:
            user = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if user is None:
                raise ValidationError("Conta não encontrada.")
            now = self._now()
            conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                         (password_hash, now, user["id"]))
            revoked = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user["id"])).rowcount
        return {"status": "password_reset", "sessions_revoked": revoked}

    def list_members(self, actor: Principal) -> list[dict[str, Any]]:
        if not isinstance(actor, Principal):
            raise PermissionDeniedError("Sessão obrigatória.")
        with self._transaction() as conn:
            rows = conn.execute(
                """SELECT u.id, u.email, u.display_name, m.role, m.created_at
                     FROM memberships m JOIN users u ON u.id = m.user_id
                    WHERE m.org_id = ? ORDER BY m.created_at, u.email""",
                (actor.org_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def resend_verification(self, email: str, *, ip: str | None = None) -> dict[str, Any]:
        email = self._normalize_email(email)
        ip = self._normalize_ip(ip)
        now = self._now()
        _, subjects = self._rate_subjects(email, ip)
        result: dict[str, Any] = {
            "status": "accepted",
            "message": "Se houver uma conta pendente, enviaremos novas instruções de verificação.",
        }
        with self._transaction() as conn:
            self._check_rate_limits(conn, "resend_verification", subjects, now)
            self._record_failure_conn(conn, "resend_verification", subjects, now)
            user = conn.execute(
                "SELECT id, email FROM users WHERE email = ? AND email_verified_at IS NULL", (email,)
            ).fetchone()
            if user is None:
                return result
            token, expires_at = self._issue_one_time_token(conn, user["id"], "verify_email", now)
        self._deliver("verify_email", email, token)
        if self.development:
            result.update(verification_token=token, verification_expires_at=expires_at)
        return result

    def verify_email(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or not 16 <= len(token) <= 512:
            raise TokenError("O link de verificação é inválido ou expirou.")
        now = self._now()
        token_hash = self._token_hash(token, "verify_email")
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM one_time_tokens WHERE token_hash = ? AND purpose = 'verify_email'",
                (token_hash,),
            ).fetchone()
            if row is None or row["used_at"] is not None or int(row["expires_at"]) <= now:
                raise TokenError("O link de verificação é inválido ou expirou.")
            claimed = conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE id = ? AND used_at IS NULL",
                (now, row["id"]),
            )
            if claimed.rowcount != 1:
                raise TokenError("O link de verificação é inválido ou expirou.")
            conn.execute(
                "UPDATE users SET email_verified_at = ?, updated_at = ? WHERE id = ?",
                (now, now, row["user_id"]),
            )
            conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE user_id = ? AND purpose = 'verify_email' AND used_at IS NULL",
                (now, row["user_id"]),
            )
            public = self._public_user_conn(conn, row["user_id"])
        return {"status": "verified", "message": "Email verificado. Você já pode entrar.", "user": public}

    def _principal_conn(
        self, conn: sqlite3.Connection, session: sqlite3.Row, raw_token: str
    ) -> Principal | None:
        row = conn.execute(
            """SELECT u.email, u.is_admin, u.email_verified_at, m.role
               FROM users u JOIN memberships m ON m.user_id = u.id
              WHERE u.id = ? AND m.org_id = ?""",
            (session["user_id"], session["org_id"]),
        ).fetchone()
        if row is None or row["email_verified_at"] is None:
            return None
        roles = sorted({row["role"], "admin"} if row["is_admin"] else {row["role"]})
        return Principal(
            user_id=session["user_id"],
            org_id=session["org_id"],
            email=row["email"],
            roles=tuple(roles),
            session_id=session["id"],
            csrf_token=self._csrf_token(raw_token, session["id"]),
        )

    @staticmethod
    def _session_is_valid(session: sqlite3.Row, now: int, idle_ttl: int) -> bool:
        return (
            session["revoked_at"] is None
            and int(session["expires_at"]) > now
            and int(session["last_seen_at"]) + idle_ttl > now
        )

    def _new_session(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        org_id: str,
        *,
        now: int,
        ip: str | None,
        user_agent: str | None,
    ) -> AuthSession:
        token = self._opaque_token()
        session_id = self._id("ses")
        expires_at = now + self.session_ttl
        conn.execute(
            """INSERT INTO sessions(
                id, user_id, org_id, token_hash, created_at, last_seen_at,
                expires_at, revoked_at, replaced_by, ip_address, user_agent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)""",
            (
                session_id,
                user_id,
                org_id,
                self._token_hash(token, "session"),
                now,
                now,
                expires_at,
                ip,
                (user_agent or "")[:512] or None,
            ),
        )
        session = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        principal = self._principal_conn(conn, session, token)
        if principal is None:
            raise AuthenticationError("Verifique seu email antes de entrar.")
        return AuthSession(token, principal, expires_at, min(expires_at, now + self.idle_ttl))

    def login(
        self,
        email: str,
        password: str,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
        organization_id: str | None = None,
    ) -> AuthSession:
        email = self._normalize_email(email)
        if not isinstance(password, str) or len(password) > PASSWORD_MAX_LENGTH:
            raise AuthenticationError("Email ou senha inválidos.")
        ip = self._normalize_ip(ip)
        now = self._now()
        account, subjects = self._rate_subjects(email, ip)
        with self._transaction() as conn:
            self._check_rate_limits(conn, "login", subjects, now)
            user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        stored_hash = user["password_hash"] if user else self._dummy_password_hash
        valid, replacement = self._verify_password(stored_hash, password)
        if user is None or not valid:
            self._record_failure("login", subjects, self._now())
            raise AuthenticationError("Email ou senha inválidos.")
        if user["email_verified_at"] is None:
            raise AuthenticationError("Verifique seu email antes de entrar.")
        with self._transaction() as conn:
            now = self._now()
            self._check_rate_limits(conn, "login", subjects, now)
            if organization_id is None:
                membership = conn.execute(
                    "SELECT org_id FROM memberships WHERE user_id = ? ORDER BY created_at, org_id LIMIT 1",
                    (user["id"],),
                ).fetchone()
            else:
                membership = conn.execute(
                    "SELECT org_id FROM memberships WHERE user_id = ? AND org_id = ?",
                    (user["id"], organization_id),
                ).fetchone()
            if membership is None:
                raise PermissionDeniedError("A conta não participa dessa organização.")
            if replacement is not None:
                conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                    (replacement, now, user["id"]),
                )
            self._clear_account_rate_limit(conn, "login", account)
            session = self._new_session(
                conn,
                user["id"],
                membership["org_id"],
                now=now,
                ip=ip,
                user_agent=user_agent,
            )
        return session

    def authenticate(self, token: str | None) -> Principal | None:
        """Authenticate a cookie token and slide only its idle expiration."""

        if not isinstance(token, str) or not 16 <= len(token) <= 512:
            return None
        now = self._now()
        token_hash = self._token_hash(token, "session")
        with self._transaction() as conn:
            session = conn.execute("SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)).fetchone()
            if session is None:
                return None
            if not self._session_is_valid(session, now, self.idle_ttl):
                if session["revoked_at"] is None:
                    conn.execute("UPDATE sessions SET revoked_at = ? WHERE id = ?", (now, session["id"]))
                return None
            principal = self._principal_conn(conn, session, token)
            if principal is None:
                conn.execute("UPDATE sessions SET revoked_at = ? WHERE id = ?", (now, session["id"]))
                return None
            if int(session["last_seen_at"]) != now:
                conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, session["id"]))
            return principal

    def refresh(self, token: str | None) -> AuthSession:
        """Rotate both opaque token and session ID; the old token stops working."""

        if not isinstance(token, str) or not 16 <= len(token) <= 512:
            raise AuthenticationError("Sessão inválida ou expirada.")
        new_token = self._opaque_token()
        new_session_id = self._id("ses")
        token_hash = self._token_hash(token, "session")
        with self._transaction() as conn:
            now = self._now()
            old = conn.execute("SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)).fetchone()
            if old is None or not self._session_is_valid(old, now, self.idle_ttl):
                raise AuthenticationError("Sessão inválida ou expirada.")
            if self._principal_conn(conn, old, token) is None:
                raise AuthenticationError("Sessão inválida ou expirada.")
            expires_at = now + self.session_ttl
            conn.execute(
                """INSERT INTO sessions(
                    id, user_id, org_id, token_hash, created_at, last_seen_at,
                    expires_at, revoked_at, replaced_by, ip_address, user_agent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)""",
                (
                    new_session_id,
                    old["user_id"],
                    old["org_id"],
                    self._token_hash(new_token, "session"),
                    now,
                    now,
                    expires_at,
                    old["ip_address"],
                    old["user_agent"],
                ),
            )
            updated = conn.execute(
                "UPDATE sessions SET revoked_at = ?, replaced_by = ? WHERE id = ? AND revoked_at IS NULL",
                (now, new_session_id, old["id"]),
            )
            if updated.rowcount != 1:
                raise AuthenticationError("Sessão inválida ou expirada.")
            new_row = conn.execute("SELECT * FROM sessions WHERE id = ?", (new_session_id,)).fetchone()
            principal = self._principal_conn(conn, new_row, new_token)
            if principal is None:
                raise AuthenticationError("Sessão inválida ou expirada.")
            return AuthSession(new_token, principal, expires_at, min(expires_at, now + self.idle_ttl))

    def logout(self, token: str | None) -> bool:
        if not isinstance(token, str) or not 16 <= len(token) <= 512:
            return False
        with self._transaction() as conn:
            result = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (self._now(), self._token_hash(token, "session")),
            )
            return result.rowcount == 1

    def list_sessions(self, token: str) -> list[dict[str, Any]]:
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        now = self._now()
        with self._transaction() as conn:
            rows = conn.execute(
                """SELECT id, created_at, last_seen_at, expires_at, ip_address, user_agent
                   FROM sessions
                  WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ?
                    AND last_seen_at + ? > ?
                  ORDER BY created_at DESC, id DESC""",
                (principal.user_id, now, self.idle_ttl, now),
            ).fetchall()
            return [
                {
                    "session_id": row["id"],
                    "created_at": row["created_at"],
                    "last_seen_at": row["last_seen_at"],
                    "expires_at": row["expires_at"],
                    "idle_expires_at": min(int(row["expires_at"]), int(row["last_seen_at"]) + self.idle_ttl),
                    "ip_address": row["ip_address"],
                    "user_agent": row["user_agent"],
                    "current": row["id"] == principal.session_id,
                }
                for row in rows
            ]

    def revoke_session(self, token: str, session_id: str) -> bool:
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        if not isinstance(session_id, str):
            return False
        with self._transaction() as conn:
            result = conn.execute(
                """UPDATE sessions SET revoked_at = ?
                  WHERE id = ? AND user_id = ? AND revoked_at IS NULL""",
                (self._now(), session_id, principal.user_id),
            )
            return result.rowcount == 1

    def revoke_all_sessions(self, token: str, *, keep_current: bool = False) -> int:
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        with self._transaction() as conn:
            if keep_current:
                result = conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND id <> ? AND revoked_at IS NULL",
                    (self._now(), principal.user_id, principal.session_id),
                )
            else:
                result = conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (self._now(), principal.user_id),
                )
            return result.rowcount

    def verify_csrf(self, principal: Principal, csrf_token: str | None) -> bool:
        """Validate a request token against the authenticated session principal."""

        if not isinstance(principal, Principal) or not isinstance(csrf_token, str) or not csrf_token:
            return False
        return hmac.compare_digest(principal.csrf_token, csrf_token)

    def request_password_reset(self, email: str, *, ip: str | None = None) -> dict[str, Any]:
        email = self._normalize_email(email)
        ip = self._normalize_ip(ip)
        now = self._now()
        _, subjects = self._rate_subjects(email, ip)
        result: dict[str, Any] = {
            "status": "accepted",
            "message": "Se o email estiver cadastrado, enviaremos instruções para redefinir a senha.",
        }
        with self._transaction() as conn:
            self._check_rate_limits(conn, "password_reset_request", subjects, now)
            self._record_failure_conn(conn, "password_reset_request", subjects, now)
            user = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if user is None:
                return result
            token, expires_at = self._issue_one_time_token(conn, user["id"], "password_reset", now)
        self._deliver("password_reset", email, token)
        if self.development:
            result.update(reset_token=token, reset_expires_at=expires_at)
        return result

    def reset_password(self, token: str, new_password: str, *, ip: str | None = None) -> dict[str, Any]:
        self._validate_password(new_password)
        if not isinstance(token, str) or not 16 <= len(token) <= 512:
            raise TokenError("O link de redefinição é inválido, expirado ou já foi usado.")
        ip = self._normalize_ip(ip)
        now = self._now()
        subjects = [subject for subject in (self._ip_subject(ip),) if subject]
        token_hash = self._token_hash(token, "password_reset")
        with self._transaction() as conn:
            self._check_rate_limits(conn, "password_reset", subjects, now)
            row = conn.execute(
                "SELECT * FROM one_time_tokens WHERE token_hash = ? AND purpose = 'password_reset'",
                (token_hash,),
            ).fetchone()
            if row is None or row["used_at"] is not None or int(row["expires_at"]) <= now:
                self._record_failure_conn(conn, "password_reset", subjects, now)
                raise TokenError("O link de redefinição é inválido, expirado ou já foi usado.")
        password_hash = self._hash_password(new_password)
        with self._transaction() as conn:
            now = self._now()
            self._check_rate_limits(conn, "password_reset", subjects, now)
            row = conn.execute(
                "SELECT * FROM one_time_tokens WHERE token_hash = ? AND purpose = 'password_reset'",
                (token_hash,),
            ).fetchone()
            if row is None or row["used_at"] is not None or int(row["expires_at"]) <= now:
                self._record_failure_conn(conn, "password_reset", subjects, now)
                raise TokenError("O link de redefinição é inválido, expirado ou já foi usado.")
            claimed = conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE id = ? AND used_at IS NULL",
                (now, row["id"]),
            )
            if claimed.rowcount != 1:
                raise TokenError("O link de redefinição é inválido, expirado ou já foi usado.")
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (password_hash, now, row["user_id"]),
            )
            conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE user_id = ? AND purpose = 'password_reset' AND used_at IS NULL",
                (now, row["user_id"]),
            )
            revoked = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, row["user_id"]),
            ).rowcount
            public = self._public_user_conn(conn, row["user_id"])
        return {
            "status": "password_reset",
            "message": "Senha redefinida. Entre com a nova senha.",
            "sessions_revoked": revoked,
            "user": public,
        }

    def change_password(
        self,
        token: str,
        current_password: str,
        new_password: str,
        *,
        ip: str | None = None,
    ) -> dict[str, Any]:
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        self._validate_password(new_password)
        if not isinstance(current_password, str) or len(current_password) > PASSWORD_MAX_LENGTH:
            raise AuthenticationError("A senha atual está incorreta.")
        ip = self._normalize_ip(ip)
        now = self._now()
        account, subjects = self._rate_subjects(principal.email, ip)
        with self._transaction() as conn:
            self._check_rate_limits(conn, "change_password", subjects, now)
            user = conn.execute("SELECT password_hash FROM users WHERE id = ?", (principal.user_id,)).fetchone()
        valid, _ = self._verify_password(user["password_hash"], current_password)
        if not valid:
            self._record_failure("change_password", subjects, self._now())
            raise AuthenticationError("A senha atual está incorreta.")
        password_hash = self._hash_password(new_password)
        with self._transaction() as conn:
            now = self._now()
            self._check_rate_limits(conn, "change_password", subjects, now)
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (password_hash, now, principal.user_id),
            )
            conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE user_id = ? AND purpose = 'password_reset' AND used_at IS NULL",
                (now, principal.user_id),
            )
            revoked = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, principal.user_id),
            ).rowcount
            self._clear_account_rate_limit(conn, "change_password", account)
        return {
            "status": "password_changed",
            "message": "Senha alterada. Entre novamente com a nova senha.",
            "sessions_revoked": revoked,
        }

    def update_profile(
        self,
        token: str,
        *,
        display_name: str | None = None,
        organization_name: str | None = None,
        email: str | None = None,
        current_password: str | None = None,
        ip: str | None = None,
    ) -> dict[str, Any]:
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        if display_name is None and organization_name is None and email is None:
            raise ValidationError("Informe ao menos uma alteração de perfil.")
        if display_name is not None:
            display_name = self._clean_name(display_name, "o nome")
        if organization_name is not None:
            organization_name = self._clean_name(organization_name, "o nome da organização")
        new_email = self._normalize_email(email) if email is not None else None
        email_changed = new_email is not None and new_email != principal.email
        ip = self._normalize_ip(ip)
        if email_changed:
            if current_password is None:
                raise PermissionDeniedError("Confirme a senha atual para alterar o email.")
            now = self._now()
            account, subjects = self._rate_subjects(principal.email, ip)
            with self._transaction() as conn:
                self._check_rate_limits(conn, "change_email", subjects, now)
                user = conn.execute(
                    "SELECT password_hash FROM users WHERE id = ?", (principal.user_id,)
                ).fetchone()
            valid, _ = self._verify_password(user["password_hash"], current_password)
            if not valid:
                self._record_failure("change_email", subjects, now)
                raise AuthenticationError("A senha atual está incorreta.")
            with self._transaction() as conn:
                self._clear_account_rate_limit(conn, "change_email", account)

        verification_token: str | None = None
        verification_expires_at: int | None = None
        try:
            with self._transaction() as conn:
                now = self._now()
                if new_email is not None and conn.execute(
                    "SELECT 1 FROM users WHERE email = ? AND id <> ?", (new_email, principal.user_id)
                ).fetchone():
                    raise ValidationError("Não foi possível usar esse email.")
                if display_name is not None:
                    conn.execute(
                        "UPDATE users SET display_name = ?, updated_at = ? WHERE id = ?",
                        (display_name, now, principal.user_id),
                    )
                if organization_name is not None:
                    membership = conn.execute(
                        "SELECT role FROM memberships WHERE user_id = ? AND org_id = ?",
                        (principal.user_id, principal.org_id),
                    ).fetchone()
                    if membership is None or membership["role"] not in {"owner", "admin"}:
                        raise PermissionDeniedError("Seu papel não permite alterar a organização.")
                    conn.execute(
                        "UPDATE organizations SET name = ?, updated_at = ? WHERE id = ?",
                        (organization_name, now, principal.org_id),
                    )
                if email_changed:
                    conn.execute(
                        """UPDATE users SET email = ?, email_verified_at = NULL, updated_at = ?
                           WHERE id = ?""",
                        (new_email, now, principal.user_id),
                    )
                    conn.execute(
                        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                        (now, principal.user_id),
                    )
                    verification_token, verification_expires_at = self._issue_one_time_token(
                        conn, principal.user_id, "verify_email", now
                    )
                public = self._public_user_conn(conn, principal.user_id)
        except sqlite3.IntegrityError:
            raise ValidationError("Não foi possível atualizar o perfil.") from None
        result: dict[str, Any] = {
            "status": "verification_required" if email_changed else "updated",
            "message": "Email alterado. Verifique o novo endereço." if email_changed else "Perfil atualizado.",
            "user": public,
        }
        if email_changed:
            self._deliver("verify_email", new_email, verification_token or "")
            if self.development:
                result.update(
                    verification_token=verification_token,
                    verification_expires_at=verification_expires_at,
                )
        return result

    def cookie_header(self, token: str | AuthSession | None, *, max_age: int | None = None) -> str:
        """Build the Set-Cookie value; ``None`` creates a clearing cookie."""

        if isinstance(token, AuthSession):
            if max_age is None:
                max_age = max(0, token.expires_at - self._now())
            token = token.token
        parts = [f"{self.cookie_name}={token or ''}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if self.secure_cookie:
            parts.append("Secure")
        if token is None:
            parts.extend(("Max-Age=0", "Expires=Thu, 01 Jan 1970 00:00:00 GMT"))
        else:
            if not isinstance(token, str) or not 16 <= len(token) <= 512:
                raise ValueError("Token de sessão inválido.")
            if max_age is None:
                max_age = self.session_ttl
            if not isinstance(max_age, int) or isinstance(max_age, bool) or max_age < 0:
                raise ValueError("max_age deve ser um inteiro não negativo.")
            parts.append(f"Max-Age={max_age}")
        return "; ".join(parts)

    def token_from_cookie(self, cookie_header: str | None) -> str | None:
        if not cookie_header or len(cookie_header) > 8192:
            return None
        cookies = SimpleCookie()
        try:
            cookies.load(cookie_header)
        except CookieError:
            return None
        morsel = cookies.get(self.cookie_name)
        return morsel.value if morsel is not None else None

    def authenticate_handler(self, handler: Any) -> Principal | None:
        """Authenticate directly from a BaseHTTPRequestHandler-compatible object."""

        return self.authenticate(self.token_from_cookie(handler.headers.get("Cookie")))

    @staticmethod
    def handler_ip(handler: Any) -> str | None:
        """Use the socket peer, never an untrusted forwarding header."""

        address = getattr(handler, "client_address", None)
        return str(address[0]) if address else None

    @staticmethod
    def _principal_payload(principal: Principal) -> dict[str, Any]:
        return {
            "user_id": principal.user_id,
            "org_id": principal.org_id,
            "email": principal.email,
            "roles": list(principal.roles),
            "session_id": principal.session_id,
            "csrf_token": principal.csrf_token,
        }

    def _session_response(self, session: AuthSession, status: int = 200) -> AuthResponse:
        return AuthResponse(
            status,
            {
                "status": "authenticated",
                "authenticated": True,
                "principal": self._principal_payload(session.principal),
                "user": self.public_user(session.principal),
                "expires_at": session.expires_at,
                "idle_expires_at": session.idle_expires_at,
            },
            {"Set-Cookie": self.cookie_header(session)},
        )

    def _require_api_principal(
        self, cookie: str | None, csrf_token: str | None, *, require_csrf: bool
    ) -> tuple[str, Principal]:
        token = self.token_from_cookie(cookie)
        principal = self.authenticate(token)
        if principal is None:
            raise AuthenticationError("Sessão inválida ou expirada.")
        if require_csrf and not self.verify_csrf(principal, csrf_token):
            raise PermissionDeniedError("Token CSRF inválido.")
        if token is None:  # For type checkers; authenticate already established it.
            raise AuthenticationError("Sessão inválida ou expirada.")
        return token, principal

    def dispatch(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        cookie: str | None = None,
        csrf_token: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> AuthResponse:
        """Framework-free ``/api/auth/*`` adapter for BaseHTTPRequestHandler.

        It never writes to a socket. The caller serializes ``payload`` and copies
        ``headers``. Session bearer tokens are returned only in ``Set-Cookie``,
        never in JSON. The handler remains responsible for Host/Origin policy,
        request-size limits, JSON parsing and transport security.
        """

        method = method.upper()
        path = path.rstrip("/") or "/"
        data = dict(payload or {})
        try:
            if method == "POST" and path == "/api/auth/register":
                result = self.register(
                    data.get("email"),
                    data.get("password"),
                    display_name=data.get("display_name"),
                    organization_name=data.get("organization_name"),
                    ip=ip,
                )
                return AuthResponse(201, result)
            if method == "POST" and path == "/api/auth/verify-email":
                return AuthResponse(200, self.verify_email(data.get("token")))
            if method == "POST" and path == "/api/auth/verify-email/resend":
                return AuthResponse(202, self.resend_verification(data.get("email"), ip=ip))
            if method == "POST" and path == "/api/auth/login":
                session = self.login(
                    data.get("email"),
                    data.get("password"),
                    ip=ip,
                    user_agent=user_agent,
                    organization_id=data.get("organization_id"),
                )
                return self._session_response(session)
            if method == "GET" and path == "/api/auth/session":
                principal = self.authenticate(self.token_from_cookie(cookie))
                if principal is None:
                    return AuthResponse(200, {"authenticated": False, "principal": None})
                return AuthResponse(
                    200,
                    {
                        "authenticated": True,
                        "principal": self._principal_payload(principal),
                        "user": self.public_user(principal),
                    },
                )
            if method == "POST" and path == "/api/auth/refresh":
                token, _ = self._require_api_principal(cookie, csrf_token, require_csrf=True)
                return self._session_response(self.refresh(token))
            if method == "POST" and path == "/api/auth/logout":
                token, _ = self._require_api_principal(cookie, csrf_token, require_csrf=True)
                self.logout(token)
                return AuthResponse(
                    200,
                    {"status": "logged_out", "authenticated": False},
                    {"Set-Cookie": self.cookie_header(None)},
                )
            if method == "POST" and path == "/api/auth/password-reset/request":
                return AuthResponse(202, self.request_password_reset(data.get("email"), ip=ip))
            if method == "POST" and path == "/api/auth/password-reset/confirm":
                return AuthResponse(200, self.reset_password(data.get("token"), data.get("new_password"), ip=ip))
            if method == "POST" and path == "/api/auth/password/change":
                token, _ = self._require_api_principal(cookie, csrf_token, require_csrf=True)
                result = self.change_password(
                    token,
                    data.get("current_password"),
                    data.get("new_password"),
                    ip=ip,
                )
                result["authenticated"] = False
                return AuthResponse(200, result, {"Set-Cookie": self.cookie_header(None)})
            if method in {"POST", "PATCH"} and path == "/api/auth/profile":
                token, _ = self._require_api_principal(cookie, csrf_token, require_csrf=True)
                result = self.update_profile(
                    token,
                    display_name=data.get("display_name"),
                    organization_name=data.get("organization_name"),
                    email=data.get("email"),
                    current_password=data.get("current_password"),
                    ip=ip,
                )
                if result["status"] == "verification_required":
                    result["authenticated"] = False
                    return AuthResponse(200, result, {"Set-Cookie": self.cookie_header(None)})
                return AuthResponse(200, result)
            if path == "/api/auth/members":
                _token, principal = self._require_api_principal(
                    cookie, csrf_token, require_csrf=(method != "GET"))
                if method == "GET":
                    return AuthResponse(200, {"members": self.list_members(principal)})
                if method == "POST":
                    result = self.add_member(
                        principal, data.get("email"), data.get("password"),
                        display_name=data.get("display_name"), role=data.get("role") or "member")
                    return AuthResponse(201, result)
            if method == "GET" and path == "/api/auth/sessions":
                token, _ = self._require_api_principal(cookie, None, require_csrf=False)
                return AuthResponse(200, {"sessions": self.list_sessions(token)})
            if method == "POST" and path == "/api/auth/sessions/revoke":
                token, _ = self._require_api_principal(cookie, csrf_token, require_csrf=True)
                if data.get("all") is True:
                    count = self.revoke_all_sessions(token, keep_current=data.get("keep_current") is True)
                    result: dict[str, Any] = {"status": "revoked", "sessions_revoked": count}
                    if not data.get("keep_current"):
                        result["authenticated"] = False
                        return AuthResponse(200, result, {"Set-Cookie": self.cookie_header(None)})
                    return AuthResponse(200, result)
                revoked = self.revoke_session(token, data.get("session_id"))
                return AuthResponse(200, {"status": "revoked" if revoked else "not_found", "revoked": revoked})
            raise AuthError("Rota de autenticação não encontrada.")
        except AuthError as exc:
            status = 404 if str(exc) == "Rota de autenticação não encontrada." else exc.http_status
            body: dict[str, Any] = {"status": "error", "error": exc.code, "message": str(exc)}
            headers = {"Cache-Control": "no-store"}
            if isinstance(exc, RateLimitError):
                body["retry_after"] = exc.retry_after
                headers["Retry-After"] = str(exc.retry_after)
            return AuthResponse(status, body, headers)

    @staticmethod
    def response_json(response: AuthResponse) -> bytes:
        """Serialize a dispatch response without exposing Python reprs."""

        return json.dumps(response.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sixty_four() -> int:
    """Keep slug truncation explicit without a magic global mutable value."""

    return 64


__all__ = [
    "AuthError",
    "AuthResponse",
    "AuthService",
    "AuthSession",
    "AuthenticationError",
    "DeliveryError",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PBKDF2_ITERATIONS",
    "PermissionDeniedError",
    "Principal",
    "RateLimitError",
    "SCHEMA_VERSION",
    "SESSION_COOKIE",
    "TokenError",
    "ValidationError",
]
