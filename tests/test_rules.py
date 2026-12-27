"""Tests for official KR & JP (2025/2026) statutory payroll calculators and compliance checks."""

from decimal import Decimal

from krjp_payroll_guard.rules import (
    PayrollInput,
    TaxOptimizationInput,
    calculate_and_validate_payroll,
    parse_egov_law_response,
    search_local_statutes,
    simulate_tax_optimization,
)


def test_kr_minimum_wage_2025_vs_2026_transition() -> None:
    # 10,100 KRW is valid in 2025 (min 10,030) but illegal in 2026 (min 10,320)
    res_2025 = calculate_and_validate_payroll(
        PayrollInput(country="KR", year=2025, hourly_wage=Decimal("10100"))
    )
    res_2026 = calculate_and_validate_payroll(
        PayrollInput(country="KR", year=2026, hourly_wage=Decimal("10100"))
    )
    assert res_2025.verdict == "ALLOW"
    assert res_2026.verdict == "REJECT"
    assert any(v.code == "MIN_WAGE_VIOLATION" for v in res_2026.violations)


def test_kr_overtime_night_holiday_and_2026_deductions() -> None:
    res = calculate_and_validate_payroll(
        PayrollInput(
            country="KR",
            year=2026,
            hourly_wage=Decimal("20000"),
            regular_hours=Decimal("160"),
            overtime_hours=Decimal("10"),
            weekly_overtime_hours=Decimal("10"),
            night_hours=Decimal("4"),
            holiday_hours=Decimal("10"),
            holiday_over_8h_hours=Decimal("2"),
        )
    )
    assert res.verdict == "ALLOW"
    assert res.base_pay == 3_200_000
    assert res.overtime_pay == 300_000  # 20,000 * 10 * 1.5
    assert res.night_premium_pay == 40_000  # 20,000 * 4 * 0.5
    # Holiday: 8h * 1.5 + 2h * 2.0 = 240,000 + 80,000 = 320,000
    assert res.holiday_pay == 320_000
    assert res.gross_pay == 3_860_000
    # 2026 KR employee rates: pension 4.75%, health 3.595%, LTC 13.14% of health, emp 0.90%
    assert res.deductions["national_pension"] == 183_350
    assert res.deductions["health_insurance"] == 138_767
    assert res.deductions["long_term_care"] == 18_234
    assert res.deductions["employment_insurance"] == 34_740
    assert res.net_pay_before_income_tax == res.gross_pay - res.total_deductions


def test_kr_weekly_52h_cap_reject() -> None:
    res = calculate_and_validate_payroll(
        PayrollInput(
            country="KR",
            year=2026,
            hourly_wage=Decimal("15000"),
            weekly_overtime_hours=Decimal("14"),
        )
    )
    assert res.verdict == "REJECT"
    assert any(v.code == "WEEKLY_OVERTIME_CAP_EXCEEDED" for v in res.violations)


def test_jp_tokyo_minimum_wage_2025_vs_2026_transition() -> None:
    # 1,250 JPY is valid in 2025 Tokyo (1,226) but illegal in 2026 Tokyo (1,280)
    res_2025 = calculate_and_validate_payroll(
        PayrollInput(country="JP", year=2025, hourly_wage=Decimal("1250"))
    )
    res_2026 = calculate_and_validate_payroll(
        PayrollInput(country="JP", year=2026, hourly_wage=Decimal("1250"))
    )
    assert res_2025.verdict == "ALLOW"
    assert res_2026.verdict == "REJECT"
    assert any(v.code == "MIN_WAGE_VIOLATION" for v in res_2026.violations)


def test_jp_article36_and_60h_tier_overtime_math() -> None:
    # 70h OT without special clause -> REJECT
    no_special = calculate_and_validate_payroll(
        PayrollInput(
            country="JP",
            year=2026,
            hourly_wage=Decimal("2000"),
            overtime_hours=Decimal("70"),
            has_special_article36=False,
        )
    )
    assert no_special.verdict == "REJECT"
    assert any(v.code == "ARTICLE36_STANDARD_CAP_EXCEEDED" for v in no_special.violations)

    # 70h OT with special clause + 10h night -> ALLOW; 60h@1.25x + 10h@1.50x + 10h@0.25x
    with_special = calculate_and_validate_payroll(
        PayrollInput(
            country="JP",
            year=2026,
            hourly_wage=Decimal("2000"),
            regular_hours=Decimal("160"),
            overtime_hours=Decimal("70"),
            night_hours=Decimal("10"),
            age=45,
            has_special_article36=True,
        )
    )
    assert with_special.verdict == "ALLOW"
    assert with_special.base_pay == 320_000
    assert with_special.overtime_pay == 180_000  # 60*2500 + 10*3000
    assert with_special.night_premium_pay == 5_000  # 10*500
    assert with_special.deductions["nursing_care"] > 0  # age 45 (40-64)
    assert with_special.deductions["childcare_support"] > 0  # 2026 new rate

    # Hard cap: overtime + holiday >= 100h is illegal even WITH special clause
    hard_cap = calculate_and_validate_payroll(
        PayrollInput(
            country="JP",
            year=2026,
            hourly_wage=Decimal("2000"),
            overtime_hours=Decimal("90"),
            holiday_hours=Decimal("10"),
            has_special_article36=True,
        )
    )
    assert hard_cap.verdict == "REJECT"
    assert any(v.code == "MONTHLY_HARD_CAP_EXCEEDED" for v in hard_cap.violations)


def test_local_statutes_and_egov_parser() -> None:
    kr_hits = search_local_statutes("연장", country="KR")
    jp_hits = search_local_statutes("60時間", country="JP")
    assert any(h["code"] == "KR_LSA_53" for h in kr_hits)
    assert any(h["code"] == "JP_LSA_37" for h in jp_hits)

    sample_egov = {
        "laws": [
            {
                "law_info": {"law_id": "322AC0000000049", "law_num": "昭和二十二年法律第四十九号"},
                "current_revision_info": {
                    "law_title": "労働基準法",
                    "abbrev": "労基法",
                    "category": "労働",
                    "amendment_enforcement_date": "2026-07-17",
                    "current_revision_status": "CurrentEnforced",
                },
            }
        ]
    }
    parsed = parse_egov_law_response(sample_egov)
    assert len(parsed) == 1
    assert parsed[0]["law_id"] == "322AC0000000049"
    assert parsed[0]["source"] == "jp_egov_law_api_v2"


def test_kr_and_jp_tax_optimization_and_abuse_guardrails() -> None:
    # KR 50.7M gross: meal 200k exempt + IRP 9M@16.5% (1,485,000, even when LLM passes 0) + rent 600k/mo@17% (1,224,000)
    kr_ok = simulate_tax_optimization(
        TaxOptimizationInput(
            country="KR",
            year=2026,
            annual_gross=Decimal("50700000"),
            meal_allowance_monthly=Decimal("200000"),
            irp_annual_contribution=Decimal("0"),
            monthly_rent=Decimal("600000"),
        )
    )
    assert kr_ok.verdict == "ALLOW"
    assert kr_ok.current_annual_tax_saving > 0
    assert kr_ok.card_spending_threshold == 12_675_000
    assert any(i.code == "KR_IRP_CREDIT" and i.estimated_annual_saving == 1_485_000 for i in kr_ok.recommended_items)
    assert any(i.code == "KR_RENT_CREDIT" and i.estimated_annual_saving == 1_224_000 for i in kr_ok.recommended_items)

    # KR abuse: meal > 200k/month + fake dependent -> REJECT with both violation codes
    kr_bad = simulate_tax_optimization(
        TaxOptimizationInput(
            country="KR",
            year=2026,
            annual_gross=Decimal("50700000"),
            meal_allowance_monthly=Decimal("500000"),
            claim_non_dependent_family=True,
        )
    )
    assert kr_bad.verdict == "REJECT"
    assert {v.code for v in kr_bad.violations} == {"TAX_EXEMPT_CAP_EXCEEDED", "INVALID_DEPENDENT_CLAIM"}

    # JP 6.08M gross: Furusato Nozei limit (~79,000 JPY) + iDeCo 20k/mo
    jp_ok = simulate_tax_optimization(
        TaxOptimizationInput(
            country="JP",
            year=2026,
            annual_gross=Decimal("6080000"),
            commute_allowance_monthly=Decimal("15000"),
        )
    )
    assert jp_ok.verdict == "ALLOW"
    assert jp_ok.furusato_estimated_limit is not None and 70_000 <= jp_ok.furusato_estimated_limit <= 90_000
    assert jp_ok.current_annual_tax_saving > 0
    assert any(i.code == "JP_IDECO" for i in jp_ok.recommended_items)

    # JP abuse: commute > 150k/month -> REJECT
    jp_bad = simulate_tax_optimization(
        TaxOptimizationInput(
            country="JP",
            year=2026,
            annual_gross=Decimal("6080000"),
            commute_allowance_monthly=Decimal("200000"),
        )
    )
    assert jp_bad.verdict == "REJECT"
    assert jp_bad.violations[0].code == "TAX_EXEMPT_CAP_EXCEEDED"


def test_kr_and_jp_statutory_pension_caps_and_estimated_net_pay() -> None:
    # KR 2026: monthly gross 10,000,000 KRW -> pension capped at 6,590,000 * 4.75% = 313,025 KRW
    kr_high = calculate_and_validate_payroll(
        PayrollInput(country="KR", year=2026, hourly_wage=Decimal("62500"), regular_hours=Decimal("160"))
    )
    assert kr_high.gross_pay == 10_000_000
    assert kr_high.deductions["national_pension"] == 313_025
    assert kr_high.estimated_income_tax > 0
    assert kr_high.estimated_net_pay == kr_high.net_pay_before_income_tax - kr_high.estimated_income_tax

    # JP 2026: monthly gross 800,000 JPY -> pension capped at 650,000 * 9.15% = 59,475 JPY
    jp_high = calculate_and_validate_payroll(
        PayrollInput(country="JP", year=2026, hourly_wage=Decimal("5000"), regular_hours=Decimal("160"))
    )
    assert jp_high.gross_pay == 800_000
    assert jp_high.deductions["employees_pension"] == 59_475
    assert jp_high.estimated_income_tax > 0
    assert jp_high.estimated_net_pay == jp_high.net_pay_before_income_tax - jp_high.estimated_income_tax


def test_comprehensive_kr_and_jp_tax_items_and_overseas_dependent_guard() -> None:
    # KR: card split (credit fills 25% threshold first, debit gets 30%), insurance, housing savings, hometown, medical, edu, ISA
    kr = simulate_tax_optimization(
        TaxOptimizationInput(
            country="KR",
            year=2026,
            annual_gross=Decimal("50000000"),  # 25% threshold = 12,500,000
            credit_card_annual=Decimal("14500000"),  # 2,000,000 above threshold * 15% = 300,000
            debit_cash_annual=Decimal("5000000"),  # 5,000,000 * 30% = 1,500,000 -> basic ded = 1,800,000
            transit_market_annual=Decimal("2000000"),  # 2,000,000 * 40% = 800,000 (extra cap)
            culture_sports_annual=Decimal("1000000"),  # 1,000,000 * 30% = 300,000 (extra cap) -> total ded = 2,900,000 * 16.5% = 478,500
            insurance_annual=Decimal("1200000"),  # capped at 1,000,000 * 13.2% = 132,000
            housing_savings_annual=Decimal("3000000"),  # 3M * 40% * 16.5% = 198,000
            hometown_donation_annual=Decimal("100000"),  # 100,000 full credit
            medical_expense_annual=Decimal("2500000"),  # over 3%(1.5M) = 1M * 16.5% = 165,000
            education_expense_annual=Decimal("1000000"),  # 1M * 16.5% = 165,000
            isa_or_nisa_annual=Decimal("10000000"),  # 5% = 500k * 15.4% = 77,000
        )
    )
    assert kr.verdict == "ALLOW"
    by_code = {i.code: i.estimated_annual_saving for i in kr.recommended_items}
    assert by_code["KR_CARD_DEDUCTION"] == 478_500
    assert by_code["KR_INSURANCE_CREDIT"] == 132_000
    assert by_code["KR_HOUSING_SAVINGS"] == 198_000
    assert by_code["KR_HOMETOWN_DONATION"] == 100_000
    assert by_code["KR_MEDICAL_CREDIT"] == 165_000
    assert by_code["KR_EDUCATION_CREDIT"] == 165_000
    assert by_code["KR_ISA_EXEMPT"] == 77_000
    assert "furusato_estimated_limit" not in kr.model_dump(exclude_none=True)

    # JP: life insurance (3 categories = 240k -> 120k income / 70k resident), earthquake ins, New NISA, medical vs OTC auto-choice, mortgage, lawful overseas dep
    jp = simulate_tax_optimization(
        TaxOptimizationInput(
            country="JP",
            year=2026,
            annual_gross=Decimal("6080000"),
            insurance_annual=Decimal("240000"),
            earthquake_insurance_annual=Decimal("50000"),  # max 50k income + 25k resident ded
            isa_or_nisa_annual=Decimal("1200000"),  # 5% = 60,000 * 20.315% = 12,189
            medical_expense_annual=Decimal("150000"),  # ded = 50,000
            otc_medicine_annual=Decimal("30000"),  # ded = 18,000 -> medical wins!
            housing_loan_balance=Decimal("30000000"),  # 0.7% = 210,000
            overseas_dependents_count=1,
            overseas_remittance_per_person=Decimal("400000"),  # >= 380k legal threshold
        )
    )
    assert jp.verdict == "ALLOW"
    jp_codes = {i.code: i.estimated_annual_saving for i in jp.recommended_items}
    assert jp_codes["JP_LIFE_INSURANCE"] > 0
    assert jp_codes["JP_EARTHQUAKE_INSURANCE"] > 0
    assert jp_codes["JP_NEW_NISA"] == 12_189
    assert "JP_MEDICAL_DEDUCTION" in jp_codes and "JP_SELF_MEDICATION" not in jp_codes
    assert jp_codes["JP_HOUSING_LOAN"] == 210_000
    assert jp_codes["JP_OVERSEAS_DEPENDENT"] > 0
    assert "card_spending_threshold" not in jp.model_dump(exclude_none=True)

    # JP guardrail: overseas dependent with remittance < 380,000 JPY -> REJECT
    jp_short = simulate_tax_optimization(
        TaxOptimizationInput(
            country="JP",
            year=2026,
            annual_gross=Decimal("6080000"),
            overseas_dependents_count=1,
            overseas_remittance_per_person=Decimal("200000"),
        )
    )
    assert jp_short.verdict == "REJECT"
    assert jp_short.violations[0].code == "OVERSEAS_REMITTANCE_SHORTFALL"
