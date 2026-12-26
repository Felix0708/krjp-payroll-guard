"""Short-lived HMAC approval tokens and SQLite-backed idempotency & audit store."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


class SecurityError(Exception):
    """Base error carrying a machine-readable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 hash of a JSON-serializable payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


@dataclass(frozen=True)
class VerifiedToken:
    scope: str
    actor: str
    payload_hash: str
    nonce: str
    iat: int
    exp: int


class ApprovalTokenManager:
    """Issues and verifies short-lived HMAC-SHA256 approval tokens bound to exact payloads."""

    def __init__(self, secret: str) -> None:
        if len(secret) < 16:
            raise ValueError("Approval secret must be at least 16 characters.")
        self._secret = secret.encode("utf-8")

    def issue(
        self,
        *,
        scope: str,
        actor: str,
        payload: dict[str, Any],
        ttl_seconds: int = 120,
        now: int | None = None,
    ) -> str:
        issued_at = int(time.time()) if now is None else now
        claims = {
            "scope": scope,
            "actor": actor,
            "payload_hash": canonical_payload_hash(payload),
            "nonce": secrets.token_hex(16),
            "iat": issued_at,
            "exp": issued_at + ttl_seconds,
        }
        body = _b64url_encode(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        sig = _b64url_encode(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify(
        self,
        token: str,
        *,
        expected_scope: str,
        payload: dict[str, Any],
        now: int | None = None,
    ) -> VerifiedToken:
        if not token or "." not in token:
            raise SecurityError("TOKEN_MALFORMED", "Approval token is missing or malformed.")

        parts = token.split(".")
        if len(parts) != 2:
            raise SecurityError("TOKEN_MALFORMED", "Approval token must have payload and signature parts.")
        body, sig = parts

        expected_sig = _b64url_encode(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected_sig):
            raise SecurityError("TOKEN_INVALID_SIGNATURE", "Approval token signature verification failed.")

        try:
            claims = json.loads(_b64url_decode(body).decode("utf-8"))
        except Exception as exc:
            raise SecurityError("TOKEN_MALFORMED", f"Approval token payload decode failed: {exc}") from exc

        current = int(time.time()) if now is None else now
        exp = int(claims.get("exp", 0))
        if current > exp:
            raise SecurityError("TOKEN_EXPIRED", "Approval token has expired.")

        scope = str(claims.get("scope", ""))
        if scope != expected_scope:
            raise SecurityError(
                "TOKEN_SCOPE_MISMATCH",
                f"Token scope '{scope}' does not authorize '{expected_scope}'.",
            )

        actual_hash = canonical_payload_hash(payload)
        token_hash = str(claims.get("payload_hash", ""))
        if not hmac.compare_digest(token_hash, actual_hash):
            raise SecurityError(
                "TOKEN_PAYLOAD_MISMATCH",
                "Approval token is bound to a different request payload.",
            )

        nonce = str(claims.get("nonce", ""))
        actor = str(claims.get("actor", ""))
        if not nonce or not actor:
            raise SecurityError("TOKEN_MALFORMED", "Approval token missing required nonce or actor claim.")

        return VerifiedToken(
            scope=scope,
            actor=actor,
            payload_hash=token_hash,
            nonce=nonce,
            iat=int(claims.get("iat", 0)),
            exp=exp,
        )


class GuardedWriteStore:
    """SQLite store enforcing atomic idempotency keys, single-use nonces, and audit trails."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    idempotency_key TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS used_nonces (
                    nonce TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    used_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payroll_adjustments (
                    adjustment_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    employee_id TEXT NOT NULL,
                    country TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    gross_pay INTEGER NOT NULL,
                    net_pay_before_tax INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS compliance_audits (
                    audit_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    employee_id TEXT NOT NULL,
                    country TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    citations_json TEXT NOT NULL,
                    recorded_by TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                """
            )

    def execute_idempotent(
        self,
        *,
        idempotency_key: str,
        token: VerifiedToken,
        writer: Callable[[sqlite3.Connection], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run a guarded write atomically with idempotency replay/conflict and nonce replay checks."""
        if not idempotency_key or len(idempotency_key) > 128:
            raise SecurityError("INVALID_IDEMPOTENCY_KEY", "idempotency_key must be 1..128 characters.")

        now = int(time.time())
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")

            existing = conn.execute(
                "SELECT scope, payload_hash, response_json FROM idempotency_records WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()

            if existing is not None:
                conn.execute("ROLLBACK;")
                if existing["scope"] != token.scope or existing["payload_hash"] != token.payload_hash:
                    raise SecurityError(
                        "IDEMPOTENCY_CONFLICT",
                        f"idempotency_key '{idempotency_key}' was already used with a different scope or payload.",
                    )
                cached = json.loads(existing["response_json"])
                cached["idempotent_replay"] = True
                return cached

            nonce_row = conn.execute(
                "SELECT idempotency_key FROM used_nonces WHERE nonce = ?",
                (token.nonce,),
            ).fetchone()
            if nonce_row is not None:
                conn.execute("ROLLBACK;")
                raise SecurityError(
                    "TOKEN_REPLAYED",
                    "Approval token nonce has already been consumed by another operation.",
                )

            conn.execute(
                "INSERT INTO used_nonces (nonce, idempotency_key, actor, used_at) VALUES (?, ?, ?, ?)",
                (token.nonce, idempotency_key, token.actor, now),
            )
            result = writer(conn)
            result_with_flag = {**result, "idempotent_replay": False}
            conn.execute(
                """
                INSERT INTO idempotency_records (idempotency_key, scope, payload_hash, response_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (idempotency_key, token.scope, token.payload_hash, json.dumps(result_with_flag), now),
            )
            conn.execute("COMMIT;")
            return result_with_flag
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def count_adjustments(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM payroll_adjustments").fetchone()[0])

    def count_audits(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM compliance_audits").fetchone()[0])

    def list_ledger(self, limit: int = 20) -> dict[str, list[dict[str, Any]]]:
        with self._connect() as conn:
            adjs = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM payroll_adjustments ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]
            audits = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM compliance_audits ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            ]
        return {"adjustments": adjs, "audits": audits}
