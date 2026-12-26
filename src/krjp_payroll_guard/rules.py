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
}

# Verified 2025/2026 statutory rate tables (employee burden shares)
KR_RATES: dict[RuleYear, dict[str, Decimal]] = {
    2025: {
        "min_hourly_wage": Decimal("10030"),
        "national_pension": Decimal("0.0450"),
        "health_insurance": Decimal("0.03545"),
        "long_term_care_ratio_of_health": Decimal("0.1295"),
        "employment_insurance": Decimal("0.0090"),
    },
    2026: {
        "min_hourly_wage": Decimal("10320"),
        "national_pension": Decimal("0.0475"),
        "health_insurance": Decimal("0.03595"),
        "long_term_care_ratio_of_health": Decimal("0.1314"),
        "employment_insurance": Decimal("0.0090"),
    },
}

JP_TOKYO_RATES: dict[RuleYear, dict[str, Decimal]] = {
    2025: {
        "min_hourly_wage": Decimal("1226"),
        "health_insurance": Decimal("0.04955"),  # 協会けんぽ東京 9.91% / 2
        "nursing_care": Decimal("0.00795"),  # 介護保険 1.59% / 2 (40-64歳)
        "childcare_support": Decimal("0.00000"),
        "employees_pension": Decimal("0.0915"),  # 厚生年金 18.3% / 2
        "employment_insurance": Decimal("0.0055"),  # 一般事業 5.5/1000
    },
    2026: {
        "min_hourly_wage": Decimal("1280"),
        "health_insurance": Decimal("0.04925"),  # 協会けんぽ東京 9.85% / 2
        "nursing_care": Decimal("0.00810"),  # 介護保険 1.62% / 2 (40-64歳)
        "childcare_support": Decimal("0.00115"),  # 子ども・子育て支援金 0.23% / 2
        "employees_pension": Decimal("0.0915"),  # 厚生年金 18.3% / 2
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
    verdict: Literal["ALLOW", "REJECT"]
    violations: list[ComplianceViolation]
    citations: list[str]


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

        # ponytail: omits national pension upper/lower cap & NTS simplified income tax table; uses official employee rates
        pension = _round_currency(gross_dec * rates["national_pension"], "KR")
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

        # ponytail: uses exact statutory rates directly on gross_pay rather than standard monthly remuneration grade brackets
        health = _round_currency(gross_dec * rates["health_insurance"], "JP")
        nursing = _round_currency(gross_dec * rates["nursing_care"], "JP") if 40 <= req.age < 65 else 0
        childcare = _round_currency(gross_dec * rates["childcare_support"], "JP")
        pension = _round_currency(gross_dec * rates["employees_pension"], "JP")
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
        net_pay_before_income_tax=gross_pay - total_deductions,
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
