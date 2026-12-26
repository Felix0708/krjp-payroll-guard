"""MCP Server #2: Guarded-Write server enforcing HMAC approval tokens, idempotency, and statutory hard-blocks."""

from __future__ import annotations

import json
import os
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from krjp_payroll_guard.rules import Country, PayrollInput, RuleYear, calculate_and_validate_payroll
from krjp_payroll_guard.security import ApprovalTokenManager, GuardedWriteStore, SecurityError

SCOPE_SUBMIT_ADJUSTMENT = "payroll:submit_adjustment"
SCOPE_RECORD_AUDIT = "audit:record"

GUARDED_WRITE_HINTS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
)


def adjustment_payload(
    *,
    employee_id: str,
    country: Country,
    year: RuleYear,
    hourly_wage: float,
    regular_hours: float,
    overtime_hours: float,
    weekly_overtime_hours: float,
    night_hours: float,
    holiday_hours: float,
    holiday_over_8h_hours: float,
    age: int,
    has_special_article36: bool,
    reason: str,
) -> dict[str, Any]:
    """Canonical payload structure bound into HMAC approval tokens for submit_payroll_adjustment."""
    return {
        "employee_id": employee_id,
        "country": country,
        "year": year,
        "hourly_wage": str(Decimal(str(hourly_wage))),
        "regular_hours": str(Decimal(str(regular_hours))),
        "overtime_hours": str(Decimal(str(overtime_hours))),
        "weekly_overtime_hours": str(Decimal(str(weekly_overtime_hours))),
        "night_hours": str(Decimal(str(night_hours))),
        "holiday_hours": str(Decimal(str(holiday_hours))),
        "holiday_over_8h_hours": str(Decimal(str(holiday_over_8h_hours))),
        "age": age,
        "has_special_article36": has_special_article36,
        "reason": reason,
    }


def audit_payload(
    *,
    employee_id: str,
    country: Country,
    verdict: Literal["ALLOW", "REJECT"],
    summary: str,
    citations: list[str],
) -> dict[str, Any]:
    """Canonical payload structure bound into HMAC approval tokens for record_compliance_audit."""
    return {
        "employee_id": employee_id,
        "country": country,
        "verdict": verdict,
        "summary": summary,
        "citations": sorted(citations),
    }


def build_write_server(db_path: str | Path, approval_secret: str) -> MCPServer:
    store = GuardedWriteStore(db_path)
    tokens = ApprovalTokenManager(approval_secret)

    server = MCPServer(
        name="krjp-payroll-guarded-write",
        instructions=(
            "Guarded write MCP server. Every write tool requires a short-lived HMAC approval_token "
            "bound to exact scope & payload, an idempotency_key, and passing KR/JP statutory hard-blocks."
        ),
    )

    @server.tool(annotations=GUARDED_WRITE_HINTS)
    def submit_payroll_adjustment(
        idempotency_key: str,
        approval_token: str,
        employee_id: str,
        country: Country,
        hourly_wage: float,
        reason: str,
        year: RuleYear = 2026,
        regular_hours: float = 160.0,
        overtime_hours: float = 0.0,
        weekly_overtime_hours: float = 0.0,
        night_hours: float = 0.0,
        holiday_hours: float = 0.0,
        holiday_over_8h_hours: float = 0.0,
        age: int = 30,
        has_special_article36: bool = False,
    ) -> dict[str, Any]:
        """Commit an approved KR/JP payroll adjustment with token auth, idempotency, and statutory hard-block."""
        payload = adjustment_payload(
            employee_id=employee_id,
            country=country,
            year=year,
            hourly_wage=hourly_wage,
            regular_hours=regular_hours,
            overtime_hours=overtime_hours,
            weekly_overtime_hours=weekly_overtime_hours,
            night_hours=night_hours,
            holiday_hours=holiday_hours,
            holiday_over_8h_hours=holiday_over_8h_hours,
            age=age,
            has_special_article36=has_special_article36,
            reason=reason,
        )

        # 1. Verify HMAC approval token bound to scope + exact payload before touching state.
        try:
            verified = tokens.verify(
                approval_token,
                expected_scope=SCOPE_SUBMIT_ADJUSTMENT,
                payload=payload,
            )
        except SecurityError as exc:
            return {"status": "DENIED", "error_code": exc.code, "message": exc.message}

        # 2. Enforce KR/JP statutory hard-block: even a valid human approval token CANNOT commit illegal payroll.
        calc = calculate_and_validate_payroll(
            PayrollInput(
                country=country,
                year=year,
                hourly_wage=Decimal(str(hourly_wage)),
                regular_hours=Decimal(str(regular_hours)),
                overtime_hours=Decimal(str(overtime_hours)),
                weekly_overtime_hours=Decimal(str(weekly_overtime_hours)),
                night_hours=Decimal(str(night_hours)),
                holiday_hours=Decimal(str(holiday_hours)),
                holiday_over_8h_hours=Decimal(str(holiday_over_8h_hours)),
                age=age,
                has_special_article36=has_special_article36,
            )
        )
        if calc.verdict == "REJECT":
            return {
                "status": "BLOCKED",
                "error_code": "STATUTORY_VIOLATION",
                "message": "Statutory hard-block: illegal payroll adjustment cannot be committed even with approval.",
                "violations": [v.model_dump() for v in calc.violations],
                "citations": calc.citations,
            }

        # 3. Atomic idempotent write + single-use nonce consumption.
        def _write(conn: Any) -> dict[str, Any]:
            adj_id = f"ADJ-{uuid.uuid4().hex[:12].upper()}"
            now = int(time.time())
            conn.execute(
                """
                INSERT INTO payroll_adjustments (
                    adjustment_id, idempotency_key, employee_id, country, year,
                    gross_pay, net_pay_before_tax, reason, approved_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    adj_id,
                    idempotency_key,
                    employee_id,
                    country,
                    year,
                    calc.gross_pay,
                    calc.net_pay_before_income_tax,
                    reason,
                    verified.actor,
                    now,
                ),
            )
            return {
                "status": "COMMITTED",
                "adjustment_id": adj_id,
                "employee_id": employee_id,
                "country": country,
                "year": year,
                "currency": calc.currency,
                "gross_pay": calc.gross_pay,
                "net_pay_before_income_tax": calc.net_pay_before_income_tax,
                "approved_by": verified.actor,
                "citations": calc.citations,
            }

        try:
            return store.execute_idempotent(
                idempotency_key=idempotency_key,
                token=verified,
                writer=_write,
            )
        except SecurityError as exc:
            return {"status": "DENIED", "error_code": exc.code, "message": exc.message}

    @server.tool(annotations=GUARDED_WRITE_HINTS)
    def record_compliance_audit(
        idempotency_key: str,
        approval_token: str,
        employee_id: str,
        country: Country,
        verdict: Literal["ALLOW", "REJECT"],
        summary: str,
        citations: list[str],
    ) -> dict[str, Any]:
        """Record a compliance decision (ALLOW or REJECT) into the immutable SQLite audit trail."""
        payload = audit_payload(
            employee_id=employee_id,
            country=country,
            verdict=verdict,
            summary=summary,
            citations=citations,
        )
        try:
            verified = tokens.verify(
                approval_token,
                expected_scope=SCOPE_RECORD_AUDIT,
                payload=payload,
            )
        except SecurityError as exc:
            return {"status": "DENIED", "error_code": exc.code, "message": exc.message}

        def _write(conn: Any) -> dict[str, Any]:
            audit_id = f"AUD-{uuid.uuid4().hex[:12].upper()}"
            now = int(time.time())
            conn.execute(
                """
                INSERT INTO compliance_audits (
                    audit_id, idempotency_key, employee_id, country, verdict,
                    summary, citations_json, recorded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    idempotency_key,
                    employee_id,
                    country,
                    verdict,
                    summary,
                    json.dumps(sorted(citations)),
                    verified.actor,
                    now,
                ),
            )
            return {
                "status": "RECORDED",
                "audit_id": audit_id,
                "employee_id": employee_id,
                "country": country,
                "verdict": verdict,
                "recorded_by": verified.actor,
            }

        try:
            return store.execute_idempotent(
                idempotency_key=idempotency_key,
                token=verified,
                writer=_write,
            )
        except SecurityError as exc:
            return {"status": "DENIED", "error_code": exc.code, "message": exc.message}

    return server


def main() -> None:
    db_path = os.environ.get("PAYROLL_DB_PATH", "payroll_guard.sqlite3")
    secret = os.environ.get("PAYROLL_APPROVAL_SECRET")
    if not secret:
        raise RuntimeError("PAYROLL_APPROVAL_SECRET environment variable is required to start guarded-write server.")
    build_write_server(db_path=db_path, approval_secret=secret).run(transport="stdio")


if __name__ == "__main__":
    main()
