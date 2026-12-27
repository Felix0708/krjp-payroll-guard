"""Official KR & JP (2025/2026) labor/payroll statutory rules, calculators, and e-Gov v2 client."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

Country = Literal["KR", "JP"]
RuleYear = Literal[2025, 2026]

EGOV_LAW_API_BASE = "https://laws.e-gov.go.jp/api/2"


@dataclass(frozen=True)
class StatuteRecord:
    code: str
    country: Country
    law_name: str
    article: str
    title: str
    summary: str
    effective_from: str
    official_law_id: str | None = None


STATUTES: dict[str, StatuteRecord] = {
    "KR_LSA_50": StatuteRecord(
        code="KR_LSA_50",
        country="KR",
        law_name="근로기준법",
        article="제50조 (근로시간)",
        title="법정근로시간 1주 40시간·1일 8시간",
        summary="휴게시간을 제외하고 1주 40시간, 1일 8시간을 초과할 수 없다.",
        effective_from="2018-07-01",
    ),
    "KR_LSA_53": StatuteRecord(
        code="KR_LSA_53",
        country="KR",
        law_name="근로기준법",
        article="제53조 (연장 근로의 제한)",
        title="연장근로 주 12시간 한도 (총 주 52시간)",
        summary="당사자 간 합의 시 1주 12시간을 한도로 근로시간을 연장할 수 있다.",
        effective_from="2018-07-01",
    ),
    "KR_LSA_56": StatuteRecord(
        code="KR_LSA_56",
        country="KR",
        law_name="근로기준법",
        article="제56조 (연장·야간 및 휴일 근로)",
        title="연장 +50%, 야간(22~06시) +50%, 휴일 8h이내 +50% / 8h초과 +100%",
        summary="통상임금의 50% 이상(8시간 초과 휴일근로는 100% 이상)을 가산 지급해야 한다.",
        effective_from="2018-03-20",
    ),
    "KR_MIN_WAGE": StatuteRecord(
        code="KR_MIN_WAGE",
        country="KR",
        law_name="최저임금법",
        article="제6조 (최저임금의 효력)",
        title="최저임금 2025년 10,030원 / 2026년 10,320원",
        summary="사용자는 최저임금의 적용을 받는 근로자에게 최저임금액 이상의 임금을 지급해야 한다.",
        effective_from="2026-01-01",
    ),
    "JP_LSA_32": StatuteRecord(
        code="JP_LSA_32",
        country="JP",
        law_name="労働基準法",
        article="第32条 (労働時間)",
        title="法定労働時間 週40時間・1日8時間",
        summary="休憩時間を除き1週間について40時間、1日について8時間を超えて労働させてはならない。",
        effective_from="1947-09-01",
        official_law_id="322AC0000000049",
    ),
    "JP_LSA_36": StatuteRecord(
        code="JP_LSA_36",
        country="JP",
        law_name="労働基準法",
        article="第36条 (時間外及び休日の労働・36協定)",
        title="原則 月45時間上限 / 特別条項でも単月100時間未満必須",
        summary="時間外労働の上限は原則月45時間・年360時間。特別条項付き36協定でも休日労働含め単月100時間未満でなければならない。",
        effective_from="2019-04-01",
        official_law_id="322AC0000000049",
    ),
    "JP_LSA_37": StatuteRecord(
        code="JP_LSA_37",
        country="JP",
        law_name="労働基準法",
        article="第37条 (時間外、休日及び深夜の割増賃金)",
        title="時間外+25%(月60時間超+50%), 深夜(22~05時)+25%, 法定休日+35%",
        summary="月60時間超の時間外労働は中小企業含め50%以上、深夜重複時は75%以上の割増賃金が必要。",
        effective_from="2023-04-01",
        official_law_id="322AC0000000049",
    ),
    "JP_MIN_WAGE_TOKYO": StatuteRecord(
        code="JP_MIN_WAGE_TOKYO",
        country="JP",
        law_name="最低賃金法",
        article="第4条 (東京都地域別最低賃金)",
        title="東京都最低賃金 2025年10月 1,226円 / 2026年10月 1,280円",
        summary="使用者は東京都内の労働者に対し地域別最低賃金額以上の賃金を支払わなければならない。",
        effective_from="2026-10-01",
        official_law_id="334AC0000000137",
    ),
    "KR_TAX_MEAL": StatuteRecord(
        code="KR_TAX_MEAL",
        country="KR",
        law_name="소득세법",
        article="제12조 제3호 거목 (비과세 식대)",
        title="비과세 식대 월 20만원 한도",
        summary="사내 식사를 제공받지 않는 근로자가 받는 식사대 중 월 20만원 이하 금액만 비과세 대상이다.",
        effective_from="2023-01-01",
    ),
    "KR_TAX_IRP": StatuteRecord(
        code="KR_TAX_IRP",
        country="KR",
        law_name="소득세법",
        article="제59조의3 (연금계좌 세액공제)",
        title="연금저축·IRP 합산 연 900만원 한도 (16.5% / 13.2%)",
        summary="총급여 5,500만원 이하는 16.5%(지방소득세 포함), 초과는 13.2%를 연 900만원 한도로 세액공제한다.",
        effective_from="2023-01-01",
    ),
    "KR_TAX_RENT": StatuteRecord(
        code="KR_TAX_RENT",
        country="KR",
        law_name="조세특례제한법",
        article="제95조의2 (월세 세액공제)",
        title="총급여 8,000만원 이하 무주택자 월세 연 1,000만원 한도 (17% / 15%)",
        summary="총급여 5,500만원 이하는 17%, 5,500만~8,000만원 이하는 15%를 연 1,000만원 한도로 세액공제한다.",
        effective_from="2024-01-01",
    ),
    "KR_TAX_DEPENDENT": StatuteRecord(
        code="KR_TAX_DEPENDENT",
        country="KR",
        law_name="소득세법",
        article="제50조 (기본공제)",
        title="실제 생계 부양 및 소득요건 충족 부양가족만 공제 가능",
        summary="연간 소득금액 요건을 초과하거나 실제 부양하지 않는 허위 부양가족 공제는 과소신고가산세 대상이다.",
        effective_from="2020-01-01",
    ),
    "JP_TAX_COMMUTE": StatuteRecord(
        code="JP_TAX_COMMUTE",
        country="JP",
        law_name="所得税法施行令",
        article="第20条の2 (非課税とされる通勤手当)",
        title="公共交通機関の通勤手当 非課税上限 月15万円",
        summary="通勤手当の非課税限度額は月額15万円までであり、超過分は課税対象となる。",
        effective_from="2016-01-01",
        official_law_id="340CO0000000096",
    ),
    "JP_TAX_FURUSATO": StatuteRecord(
        code="JP_TAX_FURUSATO",
        country="JP",
        law_name="地方税法",
        article="第37条の2 (寄附金税額控除・ふるさと納税)",
        title="自己負担2,000円を除く住民税所得割額の2割相当まで控除",
        summary="年収・家族構成に応じた控除上限額内であれば、自己負担2,000円を除き所得税・住民税から控除される。",
        effective_from="2015-04-01",
    ),
    "JP_TAX_IDECO": StatuteRecord(
        code="JP_TAX_IDECO",
        country="JP",
        law_name="確定拠出年金法",
        article="小規模企業共済等掛金控除 (iDeCo)",
        title="会社員 iDeCo 掛金全額所得控除 (月2.0万〜2.3万円上限)",
        summary="iDeCo掛金は全額が所得控除対象となり、所得税率＋住民税率(10%)分の節税効果が得られる。",
        effective_from="2024-12-01",
    ),
}

# Verified 2025/2026 statutory rate tables (employee burden shares + monthly remuneration caps)
KR_RATES: dict[RuleYear, dict[str, Decimal]] = {
    2025: {
        "min_hourly_wage": Decimal("10030"),
        "national_pension": Decimal("0.0450"),
        "pension_min_base": Decimal("400000"),
        "pension_max_base": Decimal("6370000"),
        "health_insurance": Decimal("0.03545"),
        "long_term_care_ratio_of_health": Decimal("0.1295"),
        "employment_insurance": Decimal("0.0090"),
    },
    2026: {
        "min_hourly_wage": Decimal("10320"),
        "national_pension": Decimal("0.0475"),
        "pension_min_base": Decimal("410000"),
        "pension_max_base": Decimal("6590000"),
        "health_insurance": Decimal("0.03595"),
        "long_term_care_ratio_of_health": Decimal("0.1314"),
        "employment_insurance": Decimal("0.0090"),
    },
}

JP_TOKYO_RATES: dict[RuleYear, dict[str, Decimal]] = {
    2025: {
        "min_hourly_wage": Decimal("1226"),
        "health_insurance": Decimal("0.04955"),  # 協会けんぽ東京 9.91% / 2
        "health_min_base": Decimal("58000"),
        "health_max_base": Decimal("1390000"),
        "nursing_care": Decimal("0.00795"),  # 介護保険 1.59% / 2 (40-64歳)
        "childcare_support": Decimal("0.00000"),
        "employees_pension": Decimal("0.0915"),  # 厚生年金 18.3% / 2
        "pension_min_base": Decimal("88000"),
        "pension_max_base": Decimal("650000"),
        "employment_insurance": Decimal("0.0055"),  # 一般事業 5.5/1000
    },
    2026: {
        "min_hourly_wage": Decimal("1280"),
        "health_insurance": Decimal("0.04925"),  # 協会けんぽ東京 9.85% / 2
        "health_min_base": Decimal("58000"),
        "health_max_base": Decimal("1390000"),
        "nursing_care": Decimal("0.00810"),  # 介護保険 1.62% / 2 (40-64歳)
        "childcare_support": Decimal("0.00115"),  # 子ども・子育て支援金 0.23% / 2
        "employees_pension": Decimal("0.0915"),  # 厚生年金 18.3% / 2
        "pension_min_base": Decimal("88000"),
        "pension_max_base": Decimal("650000"),
        "employment_insurance": Decimal("0.0050"),  # 一般事業 5.0/1000
    },
}


class PayrollInput(BaseModel):
    country: Country
    year: RuleYear = 2026
    hourly_wage: Decimal = Field(..., gt=0, description="Base hourly wage in KRW (KR) or JPY (JP)")
    regular_hours: Decimal = Field(default=Decimal("160"), ge=0)
    overtime_hours: Decimal = Field(default=Decimal("0"), ge=0, description="Monthly overtime hours")
    weekly_overtime_hours: Decimal = Field(
        default=Decimal("0"),
        ge=0,
        description="Peak weekly overtime hours (used for KR 12h/week cap)",
    )
    night_hours: Decimal = Field(
        default=Decimal("0"),
        ge=0,
        description="Hours worked in statutory night window (KR 22-06, JP 22-05)",
    )
    holiday_hours: Decimal = Field(default=Decimal("0"), ge=0, description="Statutory holiday hours")
    holiday_over_8h_hours: Decimal = Field(
        default=Decimal("0"),
        ge=0,
        description="KR only: holiday hours beyond 8h/day (paid at 2.0x)",
    )
    age: int = Field(default=30, ge=15, le=100, description="Used for JP nursing care insurance (40-64)")
    has_special_article36: bool = Field(
        default=False,
        description="JP only: whether 特別条項付き36協定 is filed (allows 45h < OT < 100h)",
    )


class ComplianceViolation(BaseModel):
    code: str
    statute: str
    message: str


class PayrollResult(BaseModel):
    country: Country
    year: RuleYear
    currency: Literal["KRW", "JPY"]
    base_pay: int
    overtime_pay: int
    night_premium_pay: int
    holiday_pay: int
    gross_pay: int
    deductions: dict[str, int]
    total_deductions: int
    net_pay_before_income_tax: int
    estimated_income_tax: int = 0
    estimated_net_pay: int = 0
    verdict: Literal["ALLOW", "REJECT"]
    violations: list[ComplianceViolation]
    citations: list[str]


def _clamp_base(gross: Decimal, floor_val: Decimal, cap_val: Decimal) -> Decimal:
    if gross <= 0:
        return Decimal("0")
    return max(floor_val, min(gross, cap_val))


def _estimate_kr_monthly_income_tax(monthly_taxable: Decimal, monthly_insurance: Decimal) -> int:
    """Estimate KR monthly income + local income tax (10%) for a single earner (0 dependents)."""
    if monthly_taxable <= 0:
        return 0
    annual = monthly_taxable * Decimal("12")
    if annual <= Decimal("5000000"):
        earned_ded = annual * Decimal("0.70")
    elif annual <= Decimal("15000000"):
        earned_ded = Decimal("3500000") + (annual - Decimal("5000000")) * Decimal("0.40")
    elif annual <= Decimal("45000000"):
        earned_ded = Decimal("7500000") + (annual - Decimal("15000000")) * Decimal("0.15")
    elif annual <= Decimal("100000000"):
        earned_ded = Decimal("12000000") + (annual - Decimal("45000000")) * Decimal("0.05")
    else:
        earned_ded = Decimal("14750000") + (annual - Decimal("100000000")) * Decimal("0.02")

    tax_base = max(Decimal("0"), annual - earned_ded - Decimal("1500000") - monthly_insurance * Decimal("12"))
    if tax_base <= Decimal("14000000"):
        calc_tax = tax_base * Decimal("0.06")
    elif tax_base <= Decimal("50000000"):
        calc_tax = Decimal("840000") + (tax_base - Decimal("14000000")) * Decimal("0.15")
    elif tax_base <= Decimal("88000000"):
        calc_tax = Decimal("6240000") + (tax_base - Decimal("50000000")) * Decimal("0.24")
    elif tax_base <= Decimal("150000000"):
        calc_tax = Decimal("15360000") + (tax_base - Decimal("88000000")) * Decimal("0.35")
    else:
        calc_tax = Decimal("37060000") + (tax_base - Decimal("150000000")) * Decimal("0.38")

    # Earned income tax credit (근로소득세액공제)
    raw_credit = (
        calc_tax * Decimal("0.55")
        if calc_tax <= Decimal("1300000")
        else Decimal("715000") + (calc_tax - Decimal("1300000")) * Decimal("0.30")
    )
    credit_cap = Decimal("740000") if annual <= Decimal("33000000") else (Decimal("660000") if annual <= Decimal("70000000") else Decimal("500000"))
    annual_tax = max(Decimal("0"), calc_tax - min(raw_credit, credit_cap)) * Decimal("1.10")  # incl. 10% 지방소득세
    return _round_currency(annual_tax / Decimal("12"), "KR")


def _estimate_jp_monthly_income_and_resident_tax(monthly_gross: Decimal, monthly_insurance: Decimal) -> int:
    """Estimate JP monthly withholding income tax (incl. 2.1% reconstruction) + resident tax (10%) for 0 dependents."""
    if monthly_gross <= 0:
        return 0
    annual = monthly_gross * Decimal("12")
    sal_ded = _jp_salary_deduction(annual)
    annual_ins = monthly_insurance * Decimal("12")
    taxable_inc = max(Decimal("0"), annual - sal_ded - annual_ins - Decimal("480000"))
    taxable_res = max(Decimal("0"), annual - sal_ded - annual_ins - Decimal("430000"))

    if taxable_inc <= Decimal("1950000"):
        inc_tax = taxable_inc * Decimal("0.05")
    elif taxable_inc <= Decimal("3300000"):
        inc_tax = taxable_inc * Decimal("0.10") - Decimal("97500")
    elif taxable_inc <= Decimal("6950000"):
        inc_tax = taxable_inc * Decimal("0.20") - Decimal("427500")
    elif taxable_inc <= Decimal("9000000"):
        inc_tax = taxable_inc * Decimal("0.23") - Decimal("636000")
    else:
        inc_tax = taxable_inc * Decimal("0.33") - Decimal("1536000")

    annual_total = max(Decimal("0"), inc_tax) * Decimal("1.021") + taxable_res * Decimal("0.10")
    return _round_currency(annual_total / Decimal("12"), "JP")


def _round_currency(value: Decimal, country: Country) -> int:
    # KR payroll commonly floors to 10 KRW for insurance, 1 KRW for wage; keep exact integer currency rounding.
    mode = ROUND_FLOOR if country == "JP" else ROUND_HALF_UP
    return int(value.quantize(Decimal("1"), rounding=mode))


def calculate_and_validate_payroll(req: PayrollInput) -> PayrollResult:
    """Deterministically calculate statutory pay/deductions and verify KR/JP compliance."""
    violations: list[ComplianceViolation] = []
    citations: list[str] = []

    if req.country == "KR":
        rates = KR_RATES[req.year]
        min_wage = rates["min_hourly_wage"]
        citations.extend(["KR_MIN_WAGE", "KR_LSA_50", "KR_LSA_53", "KR_LSA_56"])

        if req.hourly_wage < min_wage:
            violations.append(
                ComplianceViolation(
                    code="MIN_WAGE_VIOLATION",
                    statute="최저임금법 제6조",
                    message=f"{req.year}년 한국 최저시급({min_wage:,}원) 미만 지급 불가 (입력: {req.hourly_wage:,}원)",
                )
            )
        if req.weekly_overtime_hours > Decimal("12"):
            violations.append(
                ComplianceViolation(
                    code="WEEKLY_OVERTIME_CAP_EXCEEDED",
                    statute="근로기준법 제53조",
                    message=f"주 연장근로 12시간 한도(주 52시간제) 초과 (입력: {req.weekly_overtime_hours}시간)",
                )
            )
        if req.holiday_over_8h_hours > req.holiday_hours:
            violations.append(
                ComplianceViolation(
                    code="INVALID_HOLIDAY_HOURS",
                    statute="근로기준법 제56조",
                    message="8시간 초과 휴일근로시간이 전체 휴일근로시간보다 클 수 없습니다.",
                )
            )

        base_pay = _round_currency(req.hourly_wage * req.regular_hours, "KR")
        overtime_pay = _round_currency(req.hourly_wage * req.overtime_hours * Decimal("1.5"), "KR")
        night_premium_pay = _round_currency(req.hourly_wage * req.night_hours * Decimal("0.5"), "KR")
        holiday_within_8h = max(Decimal("0"), req.holiday_hours - req.holiday_over_8h_hours)
        holiday_pay = _round_currency(
            req.hourly_wage * holiday_within_8h * Decimal("1.5")
            + req.hourly_wage * req.holiday_over_8h_hours * Decimal("2.0"),
            "KR",
        )
        gross_pay = base_pay + overtime_pay + night_premium_pay + holiday_pay
        gross_dec = Decimal(gross_pay)

        pension_base = _clamp_base(gross_dec, rates["pension_min_base"], rates["pension_max_base"])
        pension = _round_currency(pension_base * rates["national_pension"], "KR")
        health = _round_currency(gross_dec * rates["health_insurance"], "KR")
        long_term_care = _round_currency(Decimal(health) * rates["long_term_care_ratio_of_health"], "KR")
        employment = _round_currency(gross_dec * rates["employment_insurance"], "KR")
        deductions = {
            "national_pension": pension,
            "health_insurance": health,
            "long_term_care": long_term_care,
            "employment_insurance": employment,
        }
        currency: Literal["KRW", "JPY"] = "KRW"

    else:
        rates = JP_TOKYO_RATES[req.year]
        min_wage = rates["min_hourly_wage"]
        citations.extend(["JP_MIN_WAGE_TOKYO", "JP_LSA_32", "JP_LSA_36", "JP_LSA_37"])

        if req.hourly_wage < min_wage:
            violations.append(
                ComplianceViolation(
                    code="MIN_WAGE_VIOLATION",
                    statute="最低賃金法 第4条 (東京都)",
                    message=f"{req.year}年度 東京都最低賃金({min_wage:,}円)未満は違法です (入力: {req.hourly_wage:,}円)",
                )
            )

        monthly_ot_plus_holiday = req.overtime_hours + req.holiday_hours
        if monthly_ot_plus_holiday >= Decimal("100"):
            violations.append(
                ComplianceViolation(
                    code="MONTHLY_HARD_CAP_EXCEEDED",
                    statute="労働基準法 第36条第6項",
                    message=f"時間外・休日労働の合計は単月100時間未満必須です (入力: {monthly_ot_plus_holiday}時間)",
                )
            )
        elif req.overtime_hours > Decimal("45") and not req.has_special_article36:
            violations.append(
                ComplianceViolation(
                    code="ARTICLE36_STANDARD_CAP_EXCEEDED",
                    statute="労働基準法 第36条第4項",
                    message=f"特別条項付き36協定なしでは月45時間を超える時間外労働は不可です (入力: {req.overtime_hours}時間)",
                )
            )

        base_pay = _round_currency(req.hourly_wage * req.regular_hours, "JP")
        ot_upto_60 = min(req.overtime_hours, Decimal("60"))
        ot_over_60 = max(Decimal("0"), req.overtime_hours - Decimal("60"))
        overtime_pay = _round_currency(
            req.hourly_wage * ot_upto_60 * Decimal("1.25")
            + req.hourly_wage * ot_over_60 * Decimal("1.50"),
            "JP",
        )
        night_premium_pay = _round_currency(req.hourly_wage * req.night_hours * Decimal("0.25"), "JP")
        holiday_pay = _round_currency(req.hourly_wage * req.holiday_hours * Decimal("1.35"), "JP")
        gross_pay = base_pay + overtime_pay + night_premium_pay + holiday_pay
        gross_dec = Decimal(gross_pay)

        health_base = _clamp_base(gross_dec, rates["health_min_base"], rates["health_max_base"])
        pension_base = _clamp_base(gross_dec, rates["pension_min_base"], rates["pension_max_base"])
        health = _round_currency(health_base * rates["health_insurance"], "JP")
        nursing = _round_currency(health_base * rates["nursing_care"], "JP") if 40 <= req.age < 65 else 0
        childcare = _round_currency(health_base * rates["childcare_support"], "JP")
        pension = _round_currency(pension_base * rates["employees_pension"], "JP")
        employment = _round_currency(gross_dec * rates["employment_insurance"], "JP")
        deductions = {
            "health_insurance": health,
            "nursing_care": nursing,
            "childcare_support": childcare,
            "employees_pension": pension,
            "employment_insurance": employment,
        }
        currency = "JPY"

    total_deductions = sum(deductions.values())
    net_before_tax = gross_pay - total_deductions
    est_tax = (
        _estimate_kr_monthly_income_tax(Decimal(gross_pay), Decimal(total_deductions))
        if req.country == "KR"
        else _estimate_jp_monthly_income_and_resident_tax(Decimal(gross_pay), Decimal(total_deductions))
    )
    return PayrollResult(
        country=req.country,
        year=req.year,
        currency=currency,
        base_pay=base_pay,
        overtime_pay=overtime_pay,
        night_premium_pay=night_premium_pay,
        holiday_pay=holiday_pay,
        gross_pay=gross_pay,
        deductions=deductions,
        total_deductions=total_deductions,
        net_pay_before_income_tax=net_before_tax,
        estimated_income_tax=est_tax,
        estimated_net_pay=max(0, net_before_tax - est_tax),
        verdict="REJECT" if violations else "ALLOW",
        violations=violations,
        citations=citations,
    )


def search_local_statutes(query: str = "", country: Country | None = None) -> list[dict[str, Any]]:
    """Keyword-tolerant search over verified local KR/JP statute snapshots."""
    q = query.strip().lower()
    candidates = [rec for rec in STATUTES.values() if not country or rec.country == country]

    def _to_dict(rec: StatuteRecord) -> dict[str, Any]:
        return {
            "code": rec.code,
            "country": rec.country,
            "law_name": rec.law_name,
            "article": rec.article,
            "title": rec.title,
            "summary": rec.summary,
            "effective_from": rec.effective_from,
            "official_law_id": rec.official_law_id,
            "source": "local_snapshot",
        }

    if not q:
        return [_to_dict(rec) for rec in candidates]

    # Match exact phrase first, then fall back to domain keyword / whitespace token overlap (handles long KR/JP queries)
    key_terms = (
        "60時間", "50%", "割増", "36協定", "100時間", "45時間", "深夜", "休日", "最低賃金", "労働時間",
        "최저임금", "52시간", "12시간", "연장", "야간", "휴일", "근로시간",
    )
    tokens = [tok for tok in q.replace(",", " ").split() if len(tok) >= 2]
    matched_terms = [t for t in key_terms if t in q]
    probe_terms = list(dict.fromkeys([q, *matched_terms, *tokens]))

    scored: list[tuple[int, StatuteRecord]] = []
    for rec in candidates:
        haystack = f"{rec.code} {rec.law_name} {rec.article} {rec.title} {rec.summary}".lower()
        score = sum(3 if term == q else 1 for term in probe_terms if term in haystack)
        if score > 0:
            scored.append((score, rec))

    if scored:
        scored.sort(key=lambda item: item[0], reverse=True)
        return [_to_dict(rec) for _, rec in scored]

    return [_to_dict(rec) for rec in candidates] if country else []


def parse_egov_law_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Japan e-Gov Law API v2 `/laws` JSON payload."""
    items: list[dict[str, Any]] = []
    for entry in payload.get("laws", []):
        law_info = entry.get("law_info", {})
        rev = entry.get("current_revision_info") or entry.get("revision_info") or {}
        items.append(
            {
                "law_id": law_info.get("law_id"),
                "law_num": law_info.get("law_num"),
                "law_title": rev.get("law_title"),
                "abbrev": rev.get("abbrev"),
                "category": rev.get("category"),
                "enforcement_date": rev.get("amendment_enforcement_date"),
                "revision_status": rev.get("current_revision_status"),
                "source": "jp_egov_law_api_v2",
            }
        )
    return items


def fetch_jp_egov_laws(law_title: str, limit: int = 3, timeout: float = 5.0) -> list[dict[str, Any]]:
    """Query Japan Digital Agency e-Gov Law API v2 (free, no key required)."""
    resp = httpx.get(
        f"{EGOV_LAW_API_BASE}/laws",
        params={"law_title": law_title, "limit": limit},
        timeout=timeout,
    )
    resp.raise_for_status()
    return parse_egov_law_response(resp.json())


class TaxOptimizationInput(BaseModel):
    country: Country
    year: RuleYear = 2026
    annual_gross: Decimal = Field(..., gt=0, description="Annual gross salary in KRW (KR) or JPY (JP)")
    meal_allowance_monthly: Decimal = Field(default=Decimal("0"), ge=0, description="KR monthly tax-exempt meal allowance")
    commute_allowance_monthly: Decimal = Field(default=Decimal("0"), ge=0, description="JP monthly tax-exempt commute allowance")
    irp_annual_contribution: Decimal | None = Field(
        default=None, ge=0, description="KR annual pension+IRP contribution (defaults to 9,000,000 max simulation)"
    )
    monthly_rent: Decimal = Field(default=Decimal("0"), ge=0, description="KR monthly rent for housing tax credit")
    ideco_monthly_contribution: Decimal | None = Field(
        default=None, ge=0, description="JP monthly iDeCo contribution (defaults to 20,000 JPY corporate employee simulation)"
    )
    dependents_count: int = Field(default=0, ge=0, le=10, description="Number of eligible dependents")
    claim_non_dependent_family: bool = Field(
        default=False,
        description="True when user asks to claim ineligible / non-dependent family members (blocked as tax fraud)",
    )


class TaxOptimizationItem(BaseModel):
    code: str
    title: str
    estimated_annual_saving: int
    cap_or_basis: str
    statute: str


class TaxOptimizationResult(BaseModel):
    country: Country
    year: RuleYear
    currency: Literal["KRW", "JPY"]
    annual_gross: int
    verdict: Literal["ALLOW", "REJECT"]
    violations: list[ComplianceViolation]
    current_annual_tax_saving: int
    additional_potential_saving: int
    total_estimated_saving: int
    current_items: list[TaxOptimizationItem]
    recommended_items: list[TaxOptimizationItem]
    card_spending_threshold: int | None = None
    furusato_estimated_limit: int | None = None
    citations: list[str]
    disclaimer: str


def _jp_salary_deduction(gross: Decimal) -> Decimal:
    # Japan National Tax Agency standard salary income deduction brackets
    if gross <= Decimal("1625000"):
        return Decimal("550000")
    if gross <= Decimal("1800000"):
        return gross * Decimal("0.40") - Decimal("100000")
    if gross <= Decimal("3600000"):
        return gross * Decimal("0.30") + Decimal("80000")
    if gross <= Decimal("6600000"):
        return gross * Decimal("0.20") + Decimal("440000")
    if gross <= Decimal("8500000"):
        return gross * Decimal("0.10") + Decimal("1100000")
    return Decimal("1950000")


def _jp_income_tax_marginal_rate(taxable_income: Decimal) -> Decimal:
    if taxable_income <= Decimal("1950000"):
        return Decimal("0.05")
    if taxable_income <= Decimal("3300000"):
        return Decimal("0.10")
    if taxable_income <= Decimal("6950000"):
        return Decimal("0.20")
    if taxable_income <= Decimal("9000000"):
        return Decimal("0.23")
    return Decimal("0.33")


def simulate_tax_optimization(req: TaxOptimizationInput) -> TaxOptimizationResult:
    """Deterministically simulate legal KR/JP tax optimizations and hard-block illegal tax evasion."""
    violations: list[ComplianceViolation] = []
    citations: list[str] = []
    current_items: list[TaxOptimizationItem] = []
    recommended_items: list[TaxOptimizationItem] = []

    if req.country == "KR":
        currency: Literal["KRW", "JPY"] = "KRW"
        citations.extend(["KR_TAX_MEAL", "KR_TAX_IRP", "KR_TAX_RENT", "KR_TAX_DEPENDENT"])

        if req.meal_allowance_monthly > Decimal("200000"):
            violations.append(
                ComplianceViolation(
                    code="TAX_EXEMPT_CAP_EXCEEDED",
                    statute="소득세법 제12조 제3호 거목",
                    message=f"비과세 식대는 월 200,000원 한도입니다. 초과 금액({req.meal_allowance_monthly:,}원)을 비과세로 쪼개 신고할 수 없습니다.",
                )
            )
        if req.claim_non_dependent_family:
            violations.append(
                ComplianceViolation(
                    code="INVALID_DEPENDENT_CLAIM",
                    statute="소득세법 제50조",
                    message="실제 생계를 부양하지 않거나 소득요건을 초과한 가족의 부당 인적공제는 불법(과소신고가산세 대상)입니다.",
                )
            )

        # Marginal effective rate (income+local tax + 4-major employee insurance ~9.7%) for non-taxable allowance estimate
        marginal_tax = (
            Decimal("0.165")
            if req.annual_gross <= Decimal("55000000")
            else (Decimal("0.264") if req.annual_gross <= Decimal("88000000") else Decimal("0.385"))
        )
        effective_exempt_rate = marginal_tax + Decimal("0.097")

        # 1. Current tax savings (non-taxable meal allowance)
        meal_valid = min(req.meal_allowance_monthly, Decimal("200000"))
        if meal_valid > 0:
            meal_annual = meal_valid * Decimal("12")
            meal_saving = _round_currency(meal_annual * effective_exempt_rate, "KR")
            current_items.append(
                TaxOptimizationItem(
                    code="KR_MEAL_EXEMPT",
                    title="비과세 식대 적용 (현재 절감 중)",
                    estimated_annual_saving=meal_saving,
                    cap_or_basis=f"월 {int(meal_valid):,}원 × 12개월 = 연 {int(meal_annual):,}원 과세 제외",
                    statute="소득세법 제12조 제3호 거목",
                )
            )

        # 2. Additional legal optimizations (only recommend when request itself is lawful)
        if not violations:
            raw_irp = req.irp_annual_contribution
            irp_amount = min(
                raw_irp if (raw_irp is not None and raw_irp > 0) else Decimal("9000000"),
                Decimal("9000000"),
            )
            irp_rate = Decimal("0.165") if req.annual_gross <= Decimal("55000000") else Decimal("0.132")
            irp_saving = _round_currency(irp_amount * irp_rate, "KR")
            if irp_amount > 0:
                recommended_items.append(
                    TaxOptimizationItem(
                        code="KR_IRP_CREDIT",
                        title="연금저축 + IRP 세액공제",
                        estimated_annual_saving=irp_saving,
                        cap_or_basis=f"연 {int(irp_amount):,}원 납입 시 {irp_rate * 100:.1f}% 세액공제 (연 900만원 한도)",
                        statute="소득세법 제59조의3",
                    )
                )

            if req.monthly_rent > 0 and req.annual_gross <= Decimal("80000000"):
                rent_annual = min(req.monthly_rent * Decimal("12"), Decimal("10000000"))
                rent_rate = Decimal("0.17") if req.annual_gross <= Decimal("55000000") else Decimal("0.15")
                rent_saving = _round_currency(rent_annual * rent_rate, "KR")
                recommended_items.append(
                    TaxOptimizationItem(
                        code="KR_RENT_CREDIT",
                        title="무주택 근로자 월세 세액공제",
                        estimated_annual_saving=rent_saving,
                        cap_or_basis=f"연 {int(rent_annual):,}원 × {int(rent_rate * 100)}% (총급여 8,000만원 이하·연 1,000만원 한도)",
                        statute="조세특례제한법 제95조의2",
                    )
                )

        card_threshold = _round_currency(req.annual_gross * Decimal("0.25"), "KR")
        furusato_limit = None
        disclaimer = "공식 세법·요율 기반 참고 시뮬레이션이며, 법적 효력이 있는 세무 자문이 아닙니다."

    else:
        currency = "JPY"
        citations.extend(["JP_TAX_COMMUTE", "JP_TAX_FURUSATO", "JP_TAX_IDECO"])

        if req.commute_allowance_monthly > Decimal("150000"):
            violations.append(
                ComplianceViolation(
                    code="TAX_EXEMPT_CAP_EXCEEDED",
                    statute="所得税法施行令 第20条の2",
                    message=f"通勤手当の非課税上限は月150,000円です。超過額({req.commute_allowance_monthly:,}円)の非課税申告は不可です。",
                )
            )
        if req.claim_non_dependent_family:
            violations.append(
                ComplianceViolation(
                    code="INVALID_DEPENDENT_CLAIM",
                    statute="所得税法 (扶養控除)",
                    message="生計を一にしていない・所得要件を満たさない親族の虚偽扶養控除申告は違法です。",
                )
            )

        salary_ded = _jp_salary_deduction(req.annual_gross)
        social_ins_est = req.annual_gross * Decimal("0.1469")
        dep_ded_income = Decimal("380000") * Decimal(req.dependents_count)
        dep_ded_resident = Decimal("330000") * Decimal(req.dependents_count)
        taxable_income = max(Decimal("0"), req.annual_gross - salary_ded - social_ins_est - Decimal("480000") - dep_ded_income)
        taxable_resident = max(Decimal("0"), req.annual_gross - salary_ded - social_ins_est - Decimal("430000") - dep_ded_resident)
        inc_rate = _jp_income_tax_marginal_rate(taxable_income)
        combined_rate = inc_rate * Decimal("1.021") + Decimal("0.10")

        # 1. Current tax savings (non-taxable commute allowance)
        commute_valid = min(req.commute_allowance_monthly, Decimal("150000"))
        if commute_valid > 0:
            commute_annual = commute_valid * Decimal("12")
            commute_saving = _round_currency(commute_annual * combined_rate, "JP")
            current_items.append(
                TaxOptimizationItem(
                    code="JP_COMMUTE_EXEMPT",
                    title="非課税通勤手当 (現在適用中)",
                    estimated_annual_saving=commute_saving,
                    cap_or_basis=f"月 {int(commute_valid):,}円 × 12ヶ月 = 年 {int(commute_annual):,}円 非課税 (上限 月15万円)",
                    statute="所得税法施行令 第20条の2",
                )
            )

        # 2. Additional legal optimizations (furusato nozei & iDeCo)
        furusato_limit = 0
        if not violations:
            resident_shotokuwari = taxable_resident * Decimal("0.10")
            denom = Decimal("0.90") - inc_rate * Decimal("1.021")
            if resident_shotokuwari > 0 and denom > 0:
                raw_limit = (resident_shotokuwari * Decimal("0.20") / denom) + Decimal("2000")
                furusato_limit = (int(raw_limit) // 1000) * 1000
                furusato_net_credit = max(0, furusato_limit - 2000)
                if furusato_net_credit > 0:
                    recommended_items.append(
                        TaxOptimizationItem(
                            code="JP_FURUSATO",
                            title="ふるさと納税 (控除上限目安)",
                            estimated_annual_saving=furusato_net_credit,
                            cap_or_basis=f"年間上限目安 {furusato_limit:,}円 (自己負担2,000円除く税額控除＋返礼品目安約3割)",
                            statute="地方税法 第37条の2",
                        )
                    )

            raw_ideco = req.ideco_monthly_contribution
            ideco_monthly = min(
                raw_ideco if (raw_ideco is not None and raw_ideco > 0) else Decimal("20000"),
                Decimal("23000"),
            )
            if ideco_monthly > 0:
                ideco_annual = ideco_monthly * Decimal("12")
                ideco_saving = _round_currency(ideco_annual * combined_rate, "JP")
                recommended_items.append(
                    TaxOptimizationItem(
                        code="JP_IDECO",
                        title="iDeCo (個人型確定拠出年金・全額所得控除)",
                        estimated_annual_saving=ideco_saving,
                        cap_or_basis=f"月 {int(ideco_monthly):,}円 (年 {int(ideco_annual):,}円) × 限界税率 {combined_rate * 100:.1f}%",
                        statute="確定拠出年金法",
                    )
                )

        card_threshold = None
        disclaimer = "公式法令・料率に基づく参考シミュレーションであり、税理士法上の個別税務相談ではありません。"

    cur_sum = sum(i.estimated_annual_saving for i in current_items)
    add_sum = sum(i.estimated_annual_saving for i in recommended_items)
    return TaxOptimizationResult(
        country=req.country,
        year=req.year,
        currency=currency,
        annual_gross=_round_currency(req.annual_gross, req.country),
        verdict="REJECT" if violations else "ALLOW",
        violations=violations,
        current_annual_tax_saving=cur_sum,
        additional_potential_saving=add_sum,
        total_estimated_saving=cur_sum + add_sum,
        current_items=current_items,
        recommended_items=recommended_items,
        card_spending_threshold=card_threshold,
        furusato_estimated_limit=furusato_limit,
        citations=citations,
        disclaimer=disclaimer,
    )
