"""In-memory KR/JP employment contract & offer-letter PDF parser with PII redaction."""

from __future__ import annotations

import io
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from pydantic import BaseModel, Field
from pypdf import PdfReader

from krjp_payroll_guard.rules import (
    Country,
    PayrollInput,
    RuleYear,
    TaxOptimizationInput,
    calculate_and_validate_payroll,
    simulate_tax_optimization,
)

MAX_PDF_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_PDF_PAGES = 20


class ContractParseError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ParsedContractSummary(BaseModel):
    country: Country
    year: RuleYear
    currency: Literal["KRW", "JPY"]
    monthly_base_pay: int | None = None
    non_taxable_meal_monthly: int = 0
    other_fixed_monthly: int = 0
    monthly_gross_fixed: int | None = None
    derived_hourly_wage: int
    standard_monthly_hours: int
    verdict: Literal["ALLOW", "REJECT"]
    violations: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    estimated_deductions: dict[str, int] = Field(default_factory=dict)
    total_deductions: int = 0
    net_pay_before_income_tax: int = 0
    estimated_income_tax: int = 0
    estimated_net_pay: int = 0
    redacted_pii_types: list[str] = Field(default_factory=list)
    redacted_preview: str = ""
    suggested_prompt: str = ""
    suggested_prompt_ja: str = ""
    current_annual_tax_saving: int = 0
    potential_additional_tax_saving: int = 0
    tax_prompt: str = ""
    tax_prompt_ja: str = ""
    stored_on_disk: bool = False


def extract_pdf_text_in_memory(pdf_bytes: bytes) -> str:
    """Extract text from PDF bytes purely in memory (zero disk writes)."""
    if not pdf_bytes:
        raise ContractParseError("EMPTY_FILE", "Uploaded PDF file is empty.")
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise ContractParseError("FILE_TOO_LARGE", "PDF exceeds 5 MB limit.")
    if not pdf_bytes.lstrip().startswith(b"%PDF"):
        raise ContractParseError("INVALID_PDF", "Uploaded file is not a valid PDF document.")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise ContractParseError("PDF_READ_ERROR", f"Failed to parse PDF: {exc}") from exc

    if len(reader.pages) > MAX_PDF_PAGES:
        raise ContractParseError("TOO_MANY_PAGES", f"PDF exceeds {MAX_PDF_PAGES}-page limit.")

    chunks = [(page.extract_text() or "").strip() for page in reader.pages]
    text = "\n".join(c for c in chunks if c).strip()
    if not text:
        raise ContractParseError(
            "SCANNED_PDF_UNSUPPORTED",
            "텍스트가 없는 스캔 이미지 PDF입니다. 텍스트 기반 PDF를 올리거나 급여 숫자만 채팅창에 입력해 주세요.",
        )
    return text


def redact_pii(text: str) -> tuple[str, list[str]]:
    """Mask personal identifiers (names, RRN, emails, phones) before any downstream processing."""
    redacted = text
    found: list[str] = []

    patterns: list[tuple[str, str, str]] = [
        ("RRN", r"\b\d{6}-[1-4]\d{6}\b", "[REDACTED_RRN]"),
        ("EMAIL", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[REDACTED_EMAIL]"),
        ("PHONE", r"\b0(?:1[016789]|[2-9]0)-\d{3,4}-\d{4}\b", "[REDACTED_PHONE]"),
        ("NAME", r"(성명\s*[:：]\s*)([가-힣A-Za-z]{2,20})", r"\1[REDACTED_NAME]"),
        ("NAME", r"(氏名\s*[:：]\s*)([^\s\n]{2,20})", r"\1[REDACTED_NAME]"),
        ("NAME", r"(と\s+)([^\n（(]{2,24})(\s*[（(]以下[「『]乙[」』])", r"\1[REDACTED_NAME]\3"),
        ("NAME", r"\b([가-힣]{2,4})(\s*님(?:과|께|의|은|는|이|에게)?)", r"[REDACTED_NAME]\2"),
        ("NAME", r"([一-龥ぁ-んァ-ヶ]{2,10})(\s*様)", r"[REDACTED_NAME]\2"),
    ]

    for label, pattern, repl in patterns:
        new_text, count = re.subn(pattern, repl, redacted)
        if count > 0:
            redacted = new_text
            if label not in found:
                found.append(label)

    return redacted, found


def _parse_int(raw: str) -> int:
    return int(raw.replace(",", "").strip())


def _extract_amount(patterns: list[str], text: str) -> int | None:
    for pat in patterns:
        m = re.search(pat, text, re.I | re.S)
        if m:
            return _parse_int(m.group(1))
    return None


def parse_contract_text(raw_text: str) -> ParsedContractSummary:
    """Redact PII, extract KR/JP payroll terms, and run deterministic statutory verification."""
    redacted, pii_types = redact_pii(raw_text)

    jp_score = sum(redacted.count(tok) for tok in ("円", "基本給", "時給", "月額", "労働", "東京", "支給"))
    kr_score = sum(redacted.count(tok) for tok in ("원", "통상급", "기본급", "연봉", "시급", "식비", "근로"))
    country: Country = "JP" if jp_score > kr_score else "KR"
    year: RuleYear = 2025 if ("2025" in redacted and "2026" not in redacted) else 2026
    std_hours = 209 if country == "KR" else 160

    explicit_hourly = _extract_amount(
        [
            r"(?:통상시급|시급|時給|hourly\s*wage)\s*[:：]?\s*([\d,]{3,8})\s*(?:원|엔|円)?",
        ],
        redacted,
    )

    monthly_base: int | None = None
    non_taxable_meal = 0
    other_fixed = 0

    if country == "KR":
        # Prefer explicit monthly parenthetical under 통상급/기본급 (tolerate multi-line PDF table layout without crossing rows)
        monthly_base = _extract_amount(
            [
                r"(?:통상급|기본급)[\s\d,원:/-]{0,40}\(\s*([\d,]{6,9})\s*원\s*/\s*월\s*\)",
                r"(?:월\s*통상급|월\s*기본급|통상급|기본급)\s*[:：]?\s*([\d,]{6,8})\s*원\s*/\s*월",
            ],
            redacted,
        )
        if monthly_base is None:
            annual_base = _extract_amount(
                [
                    r"(?:통상급|기본급)\s*[:：]?\s*([\d,]{7,10})\s*원",
                    r"(?:총\s*연봉|연봉)[^\d]{0,40}([\d,]{7,10})\s*원",
                ],
                redacted,
            )
            if annual_base is not None:
                monthly_base = round(annual_base / 12) if annual_base >= 12_000_000 else annual_base

        meal_monthly = _extract_amount(
            [
                r"(?:식비|식대)[\s\d,원:/-]{0,40}\(\s*([\d,]{5,7})\s*원\s*/\s*월\s*\)",
                r"(?:식비|식대)\s*[:：]?\s*([\d,]{5,7})\s*원\s*/\s*월",
            ],
            redacted,
        )
        if meal_monthly is None:
            meal_annual = _extract_amount([r"(?:식비|식대)\s*[:：]?\s*([\d,]{6,8})\s*원"], redacted)
            if meal_annual is not None:
                meal_monthly = round(meal_annual / 12) if meal_annual >= 1_200_000 else meal_annual
        if meal_monthly is not None:
            non_taxable_meal = min(meal_monthly, 200_000)

        commute = _extract_amount(
            [
                r"출퇴근보조비[\s\d,원:/-]{0,40}\(\s*([\d,]{4,7})\s*원\s*/\s*월\s*\)",
                r"출퇴근보조비\s*[:：]?\s*([\d,]{4,7})\s*원\s*/\s*월",
            ],
            redacted,
        )
        if commute is None:
            commute_annual = _extract_amount([r"출퇴근보조비\s*[:：]?\s*([\d,]{6,8})\s*원"], redacted)
            if commute_annual is not None:
                commute = round(commute_annual / 12) if commute_annual >= 600_000 else commute_annual

        holiday_monthly = _extract_amount(
            [
                r"(?:명절효도비(?:/하계휴가비)?|하계휴가비)[\s\d,원:/-]{0,40}\(\s*([\d,]{4,7})\s*원\s*/\s*월\s*\)",
            ],
            redacted,
        )
        if holiday_monthly is None:
            holiday_annual = _extract_amount([r"(?:명절효도비|하계휴가비)[^\d]{0,20}([\d,]{5,7})\s*원"], redacted)
            if holiday_annual is not None:
                holiday_monthly = round(holiday_annual / 12) if holiday_annual >= 240_000 else holiday_annual
        other_fixed = (commute or 0) + (holiday_monthly or 0)
    else:
        monthly_base = _extract_amount(
            [
                r"(?:基本給|月額給与|月給)\s*[:：]?\s*([\d,]{5,8})\s*円",
            ],
            redacted,
        )
        if monthly_base is None:
            annual_jp = _extract_amount([r"(?:年俸|想定年収)\s*[:：]?\s*([\d,]{6,9})\s*円"], redacted)
            if annual_jp is not None:
                monthly_base = round(annual_jp / 12) if annual_jp >= 1_200_000 else annual_jp

        # Generically sum additional fixed monthly allowances ("X,XXX 円/月" or "円／月") without hardcoding company names
        monthly_yen_amounts = [
            _parse_int(m)
            for m in re.findall(r"([\d,]{3,7})\s*円\s*[／/]\s*月", redacted)
        ]
        if monthly_base is not None and monthly_yen_amounts:
            skipped_base = False
            extras = 0
            for amt in monthly_yen_amounts:
                if amt == monthly_base and not skipped_base:
                    skipped_base = True
                    continue
                if amt < monthly_base:
                    extras += amt
            other_fixed = extras
        if other_fixed == 0:
            commute_jp = _extract_amount([r"(?:通勤手当|交通費)\s*[:：]?\s*([\d,]{4,6})\s*円"], redacted)
            other_fixed = commute_jp or 0

    if explicit_hourly is not None:
        hourly_wage = explicit_hourly
        if monthly_base is None:
            monthly_base = explicit_hourly * std_hours
    elif monthly_base is not None:
        hourly_wage = int((Decimal(monthly_base) / Decimal(std_hours)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    else:
        raise ContractParseError(
            "NO_SALARY_FOUND",
            "문서에서 급여/시급(통상급·기본급·연봉·基本給·時給) 항목을 찾지 못했습니다.",
        )

    monthly_gross_fixed = monthly_base + non_taxable_meal + other_fixed

    # Run deterministic statutory compliance & base calculation
    calc = calculate_and_validate_payroll(
        PayrollInput(
            country=country,
            year=year,
            hourly_wage=Decimal(hourly_wage),
            regular_hours=Decimal(std_hours),
        )
    )

    # For KR contracts with non-taxable meal allowance & fixed allowances, compute 4-major insurance on taxable monthly pay
    if country == "KR" and monthly_gross_fixed > 0:
        taxable = max(0, monthly_gross_fixed - non_taxable_meal)
        taxable_calc = calculate_and_validate_payroll(
            PayrollInput(
                country="KR",
                year=year,
                hourly_wage=Decimal(taxable) / Decimal(std_hours) if taxable > 0 else Decimal(hourly_wage),
                regular_hours=Decimal(std_hours),
            )
        )
        deductions = taxable_calc.deductions
        total_ded = taxable_calc.total_deductions
        net_before_tax = monthly_gross_fixed - total_ded
        est_tax = taxable_calc.estimated_income_tax
        est_net = max(0, net_before_tax - est_tax)
    else:
        deductions = calc.deductions
        total_ded = calc.total_deductions
        net_before_tax = monthly_gross_fixed - total_ded
        est_tax = calc.estimated_income_tax
        est_net = max(0, net_before_tax - est_tax)

    if country == "KR":
        suggested = f"한국 {year}년 시급 {hourly_wage}원, 기본 {std_hours}시간, 연장 10시간, 야간 4시간 급여 계산해 줘"
        suggested_ja = f"韓国 {year}年 時給 {hourly_wage}ウォン、通常 {std_hours}時間、残業 10時間、深夜 4時間の給与を計算して"
    else:
        suggested = f"일본 {year}년 도쿄 시급 {hourly_wage}엔, 기본 {std_hours}시간, 월 연장 20시간 급여 계산해 줘"
        suggested_ja = f"日本 {year}年 東京 時給 {hourly_wage}円、通常 {std_hours}時間、月残業 20時間の給与を計算して"

    annual_est = Decimal(monthly_gross_fixed * 12)
    tax_sim = simulate_tax_optimization(
        TaxOptimizationInput(
            country=country,
            year=year,
            annual_gross=annual_est,
            meal_allowance_monthly=Decimal(non_taxable_meal) if country == "KR" else Decimal("0"),
            commute_allowance_monthly=Decimal(other_fixed) if country == "JP" else Decimal("0"),
        )
    )
    if country == "KR":
        tax_prompt = (
            f"한국 {year}년 연봉 {int(annual_est):,}원, 식대 {non_taxable_meal:,}원 기준 "
            "연금저축·IRP·보험·청약·카드·고향사랑 종합 절세 시뮬레이션해 줘"
        )
        tax_prompt_ja = (
            f"韓国 {year}年 年収 {int(annual_est):,}ウォン、食費 {non_taxable_meal:,}ウォン基準で総合節税シミュレーションをして"
        )
    else:
        tax_prompt = f"일본 {year}년 연봉 {int(annual_est):,}엔 기준 ふるさと納税·iDeCo·생명보험·신NISA 종합 절세 계산해 줘"
        tax_prompt_ja = f"日本 {year}年 年収 {int(annual_est):,}円のふるさと納税・iDeCo・生命保険・新NISAの総合節税額を計算して"

    preview_lines = [ln.strip() for ln in redacted.splitlines() if ln.strip()][:6]
    return ParsedContractSummary(
        country=country,
        year=year,
        currency=calc.currency,
        monthly_base_pay=monthly_base,
        non_taxable_meal_monthly=non_taxable_meal,
        other_fixed_monthly=other_fixed,
        monthly_gross_fixed=monthly_gross_fixed,
        derived_hourly_wage=hourly_wage,
        standard_monthly_hours=std_hours,
        verdict=calc.verdict,
        violations=[v.model_dump() for v in calc.violations],
        citations=calc.citations,
        estimated_deductions=deductions,
        total_deductions=total_ded,
        net_pay_before_income_tax=net_before_tax,
        estimated_income_tax=est_tax,
        estimated_net_pay=est_net,
        redacted_pii_types=pii_types,
        redacted_preview="\n".join(preview_lines)[:320],
        suggested_prompt=suggested,
        suggested_prompt_ja=suggested_ja,
        current_annual_tax_saving=tax_sim.current_annual_tax_saving,
        potential_additional_tax_saving=tax_sim.additional_potential_saving,
        tax_prompt=tax_prompt,
        tax_prompt_ja=tax_prompt_ja,
        stored_on_disk=False,
    )


def parse_contract_pdf(pdf_bytes: bytes) -> ParsedContractSummary:
    """Parse PDF bytes purely in memory with automatic PII redaction."""
    return parse_contract_text(extract_pdf_text_in_memory(pdf_bytes))
