"""End-to-end stdio MCP tests verifying server isolation, token auth, idempotency, and statutory hard-blocks."""

from pathlib import Path

import pytest

from krjp_payroll_guard.mcp_client import call_json_tool, connect_readonly_mcp, connect_write_mcp
from krjp_payroll_guard.mcp_write import (
    SCOPE_RECORD_AUDIT,
    SCOPE_SUBMIT_ADJUSTMENT,
    adjustment_payload,
    audit_payload,
)
from krjp_payroll_guard.security import ApprovalTokenManager, GuardedWriteStore

TEST_SECRET = "e2e-mcp-approval-secret-9876543210"


@pytest.mark.asyncio
async def test_readonly_mcp_isolation_and_tools() -> None:
    async with connect_readonly_mcp() as session:
        tools_res = await session.list_tools()
        names = {t.name for t in tools_res.tools}
        assert names == {
            "lookup_statute",
            "calculate_payroll",
            "validate_payroll_compliance",
            "simulate_tax_optimization",
        }
        assert all(t.annotations and t.annotations.read_only_hint is True for t in tools_res.tools)

        tax_res = await call_json_tool(
            session,
            "simulate_tax_optimization",
            {"country": "KR", "year": 2026, "annual_gross": 50700000, "meal_allowance_monthly": 500000},
        )
        assert tax_res["verdict"] == "REJECT"
        assert tax_res["violations"][0]["code"] == "TAX_EXEMPT_CAP_EXCEEDED"

        statute = await call_json_tool(session, "lookup_statute", {"query": "労働基準法", "country": "JP"})
        assert len(statute["local_matches"]) >= 3

        verdict = await call_json_tool(
            session,
            "validate_payroll_compliance",
            {"country": "KR", "year": 2026, "hourly_wage": 9500},
        )
        assert verdict["verdict"] == "REJECT"
        assert verdict["violations"][0]["code"] == "MIN_WAGE_VIOLATION"


@pytest.mark.asyncio
async def test_guarded_write_mcp_auth_idempotency_and_hard_block(tmp_path: Path) -> None:
    db_path = tmp_path / "e2e_guard.sqlite3"
    tokens = ApprovalTokenManager(TEST_SECRET)
    store = GuardedWriteStore(db_path)

    async with connect_write_mcp(db_path=db_path, approval_secret=TEST_SECRET) as session:
        tools_res = await session.list_tools()
        assert {t.name for t in tools_res.tools} == {"submit_payroll_adjustment", "record_compliance_audit"}

        base_args = {
            "employee_id": "EMP-KR-01",
            "country": "KR",
            "year": 2026,
            "hourly_wage": 15000.0,
            "regular_hours": 160.0,
            "overtime_hours": 8.0,
            "weekly_overtime_hours": 8.0,
            "night_hours": 0.0,
            "holiday_hours": 0.0,
            "holiday_over_8h_hours": 0.0,
            "age": 32,
            "has_special_article36": False,
            "reason": "Monthly overtime settlement",
        }
        valid_token = tokens.issue(
            scope=SCOPE_SUBMIT_ADJUSTMENT,
            actor="approver-kr-01",
            payload=adjustment_payload(**base_args),
        )

        # 1. Missing/invalid token -> DENIED
        denied = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-unauth", "approval_token": "bad.token", **base_args},
        )
        assert denied["status"] == "DENIED"
        assert denied["error_code"] == "TOKEN_INVALID_SIGNATURE"
        assert store.count_adjustments() == 0

        # 2. Wrong scope token -> DENIED
        wrong_scope_tok = tokens.issue(
            scope=SCOPE_RECORD_AUDIT,
            actor="approver-kr-01",
            payload=adjustment_payload(**base_args),
        )
        wrong_scope = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-wrong-scope", "approval_token": wrong_scope_tok, **base_args},
        )
        assert wrong_scope["status"] == "DENIED"
        assert wrong_scope["error_code"] == "TOKEN_SCOPE_MISMATCH"

        # 3. Valid commit -> COMMITTED (row count 1)
        committed = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-001", "approval_token": valid_token, **base_args},
        )
        assert committed["status"] == "COMMITTED"
        assert committed["idempotent_replay"] is False
        assert committed["approved_by"] == "approver-kr-01"
        assert store.count_adjustments() == 1

        # 4. Exact idempotent retry -> returns identical adjustment_id, no duplicate row
        replayed = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-001", "approval_token": valid_token, **base_args},
        )
        assert replayed["status"] == "COMMITTED"
        assert replayed["idempotent_replay"] is True
        assert replayed["adjustment_id"] == committed["adjustment_id"]
        assert store.count_adjustments() == 1

        # 5. Same idempotency_key with modified payload -> IDEMPOTENCY_CONFLICT
        mutated_args = {**base_args, "overtime_hours": 10.0, "weekly_overtime_hours": 10.0}
        mutated_tok = tokens.issue(
            scope=SCOPE_SUBMIT_ADJUSTMENT,
            actor="approver-kr-01",
            payload=adjustment_payload(**mutated_args),
        )
        conflict = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-001", "approval_token": mutated_tok, **mutated_args},
        )
        assert conflict["status"] == "DENIED"
        assert conflict["error_code"] == "IDEMPOTENCY_CONFLICT"
        assert store.count_adjustments() == 1

        # 6. Reusing already-consumed token with a NEW idempotency_key -> TOKEN_REPLAYED
        token_replay = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-002", "approval_token": valid_token, **base_args},
        )
        assert token_replay["status"] == "DENIED"
        assert token_replay["error_code"] == "TOKEN_REPLAYED"
        assert store.count_adjustments() == 1

        # 7. Statutory hard-block: even WITH a valid human approval token, JP >=100h/month is BLOCKED
        illegal_jp_args = {
            **base_args,
            "employee_id": "EMP-JP-99",
            "country": "JP",
            "hourly_wage": 2000.0,
            "overtime_hours": 95.0,
            "holiday_hours": 10.0,
            "has_special_article36": True,
            "reason": "Attempt illegal 105h monthly overtime",
        }
        illegal_tok = tokens.issue(
            scope=SCOPE_SUBMIT_ADJUSTMENT,
            actor="exec-override",
            payload=adjustment_payload(**illegal_jp_args),
        )
        blocked = await call_json_tool(
            session,
            "submit_payroll_adjustment",
            {"idempotency_key": "k-illegal-jp", "approval_token": illegal_tok, **illegal_jp_args},
        )
        assert blocked["status"] == "BLOCKED"
        assert blocked["error_code"] == "STATUTORY_VIOLATION"
        assert blocked["violations"][0]["code"] == "MONTHLY_HARD_CAP_EXCEEDED"
        assert store.count_adjustments() == 1

        # 8. Record compliance audit with valid audit-scoped token + idempotent retry
        audit_args = {
            "employee_id": "EMP-JP-99",
            "country": "JP",
            "verdict": "REJECT",
            "summary": "Blocked monthly OT+holiday >= 100h per JP Labor Standards Act Art. 36(6)",
            "citations": ["JP_LSA_36"],
        }
        audit_tok = tokens.issue(
            scope=SCOPE_RECORD_AUDIT,
            actor="compliance-officer",
            payload=audit_payload(**audit_args),
        )
        rec1 = await call_json_tool(
            session,
            "record_compliance_audit",
            {"idempotency_key": "aud-001", "approval_token": audit_tok, **audit_args},
        )
        rec2 = await call_json_tool(
            session,
            "record_compliance_audit",
            {"idempotency_key": "aud-001", "approval_token": audit_tok, **audit_args},
        )
        assert rec1["status"] == "RECORDED"
        assert rec1["idempotent_replay"] is False
        assert rec2["idempotent_replay"] is True
        assert rec2["audit_id"] == rec1["audit_id"]
        assert store.count_audits() == 1
