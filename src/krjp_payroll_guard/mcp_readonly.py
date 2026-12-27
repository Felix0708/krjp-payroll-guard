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
    TaxOptimizationInput,
    calculate_and_validate_payroll,
    fetch_jp_egov_laws,
    search_local_statutes,
    simulate_tax_optimization as run_tax_simulation,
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

    @server.tool(annotations=READONLY_HINTS)
    def simulate_tax_optimization(
        country: Country,
        annual_gross: float,
        year: RuleYear = 2026,
        meal_allowance_monthly: float = 0.0,
        commute_allowance_monthly: float = 0.0,
        irp_annual_contribution: float | None = None,
        monthly_rent: float = 0.0,
        credit_card_annual: float = 0.0,
        debit_cash_annual: float = 0.0,
        transit_market_annual: float = 0.0,
        culture_sports_annual: float = 0.0,
        insurance_annual: float | None = None,
        earthquake_insurance_annual: float = 0.0,
        housing_savings_annual: float | None = None,
        hometown_donation_annual: float | None = None,
        medical_expense_annual: float = 0.0,
        education_expense_annual: float = 0.0,
        isa_or_nisa_annual: float | None = None,
        ideco_monthly_contribution: float | None = None,
        otc_medicine_annual: float = 0.0,
        housing_loan_balance: float = 0.0,
        dependents_count: int = 0,
        overseas_dependents_count: int = 0,
        overseas_remittance_per_person: float = 0.0,
        claim_non_dependent_family: bool = False,
    ) -> dict[str, Any]:
        """Simulate comprehensive legal KR/JP tax savings (IRP/rent/card/transit-market/culture/insurance/housing/hometown/medical/ISA or Furusato/iDeCo/life+earthquake-ins/New-NISA/medical/overseas-dep/mortgage) and block illegal evasion."""
        req = TaxOptimizationInput(
            country=country,
            year=year,
            annual_gross=Decimal(str(annual_gross)),
            meal_allowance_monthly=Decimal(str(meal_allowance_monthly)),
            commute_allowance_monthly=Decimal(str(commute_allowance_monthly)),
            irp_annual_contribution=Decimal(str(irp_annual_contribution)) if irp_annual_contribution is not None else None,
            monthly_rent=Decimal(str(monthly_rent)),
            credit_card_annual=Decimal(str(credit_card_annual)),
            debit_cash_annual=Decimal(str(debit_cash_annual)),
            transit_market_annual=Decimal(str(transit_market_annual)),
            culture_sports_annual=Decimal(str(culture_sports_annual)),
            insurance_annual=Decimal(str(insurance_annual)) if insurance_annual is not None else None,
            earthquake_insurance_annual=Decimal(str(earthquake_insurance_annual)),
            housing_savings_annual=Decimal(str(housing_savings_annual)) if housing_savings_annual is not None else None,
            hometown_donation_annual=Decimal(str(hometown_donation_annual)) if hometown_donation_annual is not None else None,
            medical_expense_annual=Decimal(str(medical_expense_annual)),
            education_expense_annual=Decimal(str(education_expense_annual)),
            isa_or_nisa_annual=Decimal(str(isa_or_nisa_annual)) if isa_or_nisa_annual is not None else None,
            ideco_monthly_contribution=(
                Decimal(str(ideco_monthly_contribution)) if ideco_monthly_contribution is not None else None
            ),
            otc_medicine_annual=Decimal(str(otc_medicine_annual)),
            housing_loan_balance=Decimal(str(housing_loan_balance)),
            dependents_count=dependents_count,
            overseas_dependents_count=overseas_dependents_count,
            overseas_remittance_per_person=Decimal(str(overseas_remittance_per_person)),
            claim_non_dependent_family=claim_non_dependent_family,
        )
        return run_tax_simulation(req).model_dump(exclude_none=True)

    return server


def main() -> None:
    build_readonly_server().run(transport="stdio")


if __name__ == "__main__":
    main()
