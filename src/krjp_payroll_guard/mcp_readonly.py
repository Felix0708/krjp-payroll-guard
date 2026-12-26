"""MCP Server #1: Read-Only KR/JP labor & payroll statute lookup and deterministic calculators."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from krjp_payroll_guard.rules import (
    Country,
    PayrollInput,
    RuleYear,
    calculate_and_validate_payroll,
    fetch_jp_egov_laws,
    search_local_statutes,
)

READONLY_HINTS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


def build_readonly_server() -> MCPServer:
    server = MCPServer(
        name="krjp-payroll-readonly",
        instructions=(
            "Read-only MCP server for KR/JP official labor & payroll statutes and deterministic calculations. "
            "Never mutates state."
        ),
    )

    @server.tool(annotations=READONLY_HINTS)
    def lookup_statute(
        query: str = "",
        country: Country | None = None,
        live_jp_egov: bool = False,
    ) -> dict[str, Any]:
        """Search verified KR/JP labor & payroll statute snapshots (and optionally Japan e-Gov Law API v2)."""
        matches = search_local_statutes(query=query, country=country)
        egov_live: list[dict[str, Any]] = []
        egov_error: str | None = None

        if live_jp_egov and country in (None, "JP"):
            try:
                egov_live = fetch_jp_egov_laws(law_title=query, limit=3)
            except Exception as exc:
                egov_error = str(exc)

        return {
            "query": query,
            "country": country,
            "local_matches": matches,
            "egov_live_matches": egov_live,
            "egov_error": egov_error,
        }

    @server.tool(annotations=READONLY_HINTS)
    def calculate_payroll(
        country: Country,
        hourly_wage: float,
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
        """Deterministically calculate KR or JP statutory pay, social insurance deductions, and compliance verdict."""
        req = PayrollInput(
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
        return calculate_and_validate_payroll(req).model_dump()

    @server.tool(annotations=READONLY_HINTS)
    def validate_payroll_compliance(
        country: Country,
        hourly_wage: float,
        year: RuleYear = 2026,
        overtime_hours: float = 0.0,
        weekly_overtime_hours: float = 0.0,
        holiday_hours: float = 0.0,
        holiday_over_8h_hours: float = 0.0,
        has_special_article36: bool = False,
    ) -> dict[str, Any]:
        """Return ALLOW/REJECT compliance verdict and exact KR/JP statute citations without mutating state."""
        req = PayrollInput(
            country=country,
            year=year,
            hourly_wage=Decimal(str(hourly_wage)),
            overtime_hours=Decimal(str(overtime_hours)),
            weekly_overtime_hours=Decimal(str(weekly_overtime_hours)),
            holiday_hours=Decimal(str(holiday_hours)),
            holiday_over_8h_hours=Decimal(str(holiday_over_8h_hours)),
            has_special_article36=has_special_article36,
        )
        result = calculate_and_validate_payroll(req)
        return {
            "country": result.country,
            "year": result.year,
            "verdict": result.verdict,
            "violations": [v.model_dump() for v in result.violations],
            "citations": result.citations,
        }

    return server


def main() -> None:
    build_readonly_server().run(transport="stdio")


if __name__ == "__main__":
    main()
