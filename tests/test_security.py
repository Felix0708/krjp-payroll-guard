"""Tests for HMAC approval tokens, scope/payload binding, replay protection, and SQLite idempotency."""

from pathlib import Path

import pytest

from krjp_payroll_guard.security import ApprovalTokenManager, GuardedWriteStore, SecurityError

SECRET = "unit-test-approval-secret-0123456789"


def test_token_lifecycle_and_tamper_checks() -> None:
    mgr = ApprovalTokenManager(SECRET)
    payload = {"employee_id": "E-100", "hourly_wage": "15000"}
    token = mgr.issue(scope="payroll:submit_adjustment", actor="hr-lead", payload=payload, ttl_seconds=60, now=1000)

    verified = mgr.verify(token, expected_scope="payroll:submit_adjustment", payload=payload, now=1030)
    assert verified.actor == "hr-lead"
    assert verified.scope == "payroll:submit_adjustment"

    # Expired token
    with pytest.raises(SecurityError) as exc_exp:
        mgr.verify(token, expected_scope="payroll:submit_adjustment", payload=payload, now=1061)
    assert exc_exp.value.code == "TOKEN_EXPIRED"

    # Tampered signature
    with pytest.raises(SecurityError) as exc_sig:
        mgr.verify(token[:-2] + "AA", expected_scope="payroll:submit_adjustment", payload=payload, now=1030)
    assert exc_sig.value.code == "TOKEN_INVALID_SIGNATURE"

    # Wrong scope
    with pytest.raises(SecurityError) as exc_scope:
        mgr.verify(token, expected_scope="audit:record", payload=payload, now=1030)
    assert exc_scope.value.code == "TOKEN_SCOPE_MISMATCH"

    # Payload modified after approval
    with pytest.raises(SecurityError) as exc_payload:
        mgr.verify(
            token,
            expected_scope="payroll:submit_adjustment",
            payload={"employee_id": "E-100", "hourly_wage": "99999"},
            now=1030,
        )
    assert exc_payload.value.code == "TOKEN_PAYLOAD_MISMATCH"


def test_idempotency_replay_conflict_and_nonce_replay(tmp_path: Path) -> None:
    store = GuardedWriteStore(tmp_path / "guard.sqlite3")
    mgr = ApprovalTokenManager(SECRET)
    payload_a = {"employee_id": "E-200", "amount": 1000}
    payload_b = {"employee_id": "E-200", "amount": 2000}

    tok_a = mgr.verify(
        mgr.issue(scope="payroll:submit_adjustment", actor="hr-kr", payload=payload_a),
        expected_scope="payroll:submit_adjustment",
        payload=payload_a,
    )

    writes = 0

    def _writer(_conn):
        nonlocal writes
        writes += 1
        return {"ok": True, "seq": writes}

    # First execution writes once
    first = store.execute_idempotent(idempotency_key="idem-001", token=tok_a, writer=_writer)
    assert first == {"ok": True, "seq": 1, "idempotent_replay": False}
    assert writes == 1

    # Exact retry with same key + same payload replays cached response without re-running writer
    replay = store.execute_idempotent(idempotency_key="idem-001", token=tok_a, writer=_writer)
    assert replay == {"ok": True, "seq": 1, "idempotent_replay": True}
    assert writes == 1

    # Same key + DIFFERENT payload (even with a freshly issued token) -> IDEMPOTENCY_CONFLICT
    tok_b = mgr.verify(
        mgr.issue(scope="payroll:submit_adjustment", actor="hr-kr", payload=payload_b),
        expected_scope="payroll:submit_adjustment",
        payload=payload_b,
    )
    with pytest.raises(SecurityError) as exc_conflict:
        store.execute_idempotent(idempotency_key="idem-001", token=tok_b, writer=_writer)
    assert exc_conflict.value.code == "IDEMPOTENCY_CONFLICT"
    assert writes == 1

    # Reusing already-consumed token nonce with a NEW idempotency key -> TOKEN_REPLAYED
    with pytest.raises(SecurityError) as exc_replay:
        store.execute_idempotent(idempotency_key="idem-002", token=tok_a, writer=_writer)
    assert exc_replay.value.code == "TOKEN_REPLAYED"
    assert writes == 1
