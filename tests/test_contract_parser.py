"""Tests for in-memory KR/JP contract PDF parsing, PII redaction, and /api/upload-contract."""

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from krjp_payroll_guard.contract_parser import (
    ContractParseError,
    parse_contract_pdf,
    parse_contract_text,
    redact_pii,
)
from krjp_payroll_guard.web_app import create_web_app


def _make_minimal_ascii_pdf(text: str) -> bytes:
    """Create a tiny valid single-page PDF with selectable ASCII text (no extra PDF writer deps)."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 40 720 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def test_pii_redaction_kr_and_jp() -> None:
    sample = (
        "성명: 홍길동\n홍길동 님과 함께\n주민번호 900101-1234567\n"
        "연락처 010-1234-5678 / test.user@example.com\n"
        "氏名: 山田太郎\n山田太郎 様"
    )
    redacted, kinds = redact_pii(sample)
    assert "홍길동" not in redacted
    assert "900101-1234567" not in redacted
    assert "010-1234-5678" not in redacted
    assert "test.user@example.com" not in redacted
    assert "山田太郎" not in redacted
    assert {"NAME", "RRN", "PHONE", "EMAIL"}.issubset(set(kinds))


def test_parse_synthetic_kr_offer_letter_and_min_wage_reject() -> None:
    synthetic_kr = """
    ACME Korea Offer Letter (2026)
    성명: 김가상
    김가상 님께 안내드립니다. 연락처: 010-9999-8888
    총 연봉 50,700,000 원
    통상급 46,800,000 원
    ( 3,900,000원/월)
    식비 2,400,000 원
    ( 200,000원/월)
    출퇴근보조비 1,200,000 원
    ( 100,000원/월)
    명절효도비/하계휴가비 300,000 원
    ( 25,000원/월)
    """
    res = parse_contract_text(synthetic_kr)
    assert res.country == "KR"
    assert res.year == 2026
    assert res.monthly_base_pay == 3_900_000
    assert res.non_taxable_meal_monthly == 200_000
    assert res.other_fixed_monthly == 125_000
    assert res.monthly_gross_fixed == 4_225_000
    assert res.derived_hourly_wage == 18_660
    assert res.verdict == "ALLOW"
    assert res.total_deductions == 391_125
    assert res.net_pay_before_income_tax == 3_833_875
    assert res.stored_on_disk is False
    assert "김가상" not in res.redacted_preview
    assert "010-9999-8888" not in res.redacted_preview
    assert "NAME" in res.redacted_pii_types and "PHONE" in res.redacted_pii_types

    # Also verify multi-line PDF table layout (label, annual amount, monthly parenthetical on separate lines)
    multiline_kr = (
        "2026 Offer\n통상급\n46,800,000 원\n( 3,900,000원/월)\n"
        "식비\n2,400,000 원\n( 200,000원/월)\n"
        "출퇴근보조비\n1,200,000 원\n( 100,000원/월)\n"
        "명절효도비/하계휴가비\n300,000 원\n( 25,000원/월)"
    )
    ml = parse_contract_text(multiline_kr)
    assert ml.monthly_gross_fixed == 4_225_000
    assert ml.non_taxable_meal_monthly == 200_000
    assert ml.total_deductions == 391_125

    # Below 2026 KR minimum wage (10,320 KRW) -> REJECT
    illegal_kr = "2026 근로계약서\n시급: 9,500원"
    bad = parse_contract_text(illegal_kr)
    assert bad.verdict == "REJECT"
    assert bad.violations[0]["code"] == "MIN_WAGE_VIOLATION"


def test_parse_synthetic_jp_contract() -> None:
    synthetic_jp = """
    2025年8月14日
    雇用契約書
    サンプル株式会社(以下「甲」と言う)と テスト タロウ（以下「乙」と言う）は契約を締結する。
    就業場所: 東京都港区
    基本給 320,000 円／月
    ワーク支援金 4,000 円／月
    自己成長支援金 10,000 円／月
    """
    res = parse_contract_text(synthetic_jp)
    assert res.country == "JP"
    assert res.year == 2025
    assert res.monthly_base_pay == 320_000
    assert res.other_fixed_monthly == 14_000
    assert res.monthly_gross_fixed == 334_000
    assert res.derived_hourly_wage == 2_000
    assert res.verdict == "ALLOW"
    assert "NAME" in res.redacted_pii_types
    assert "テスト タロウ" not in res.redacted_preview


def test_pdf_upload_endpoint_and_error_guards(tmp_path: Path) -> None:
    app = create_web_app(
        db_path=tmp_path / "pdf_web.sqlite3",
        approval_secret="pdf-web-test-secret-0123456789abcdef",
        check_external_status=False,
    )
    client = TestClient(app)

    # Valid minimal PDF upload
    pdf_bytes = _make_minimal_ascii_pdf("2026 KR Offer hourly wage: 18660 email: fake@example.com")
    resp = client.post("/api/upload-contract", files={"file": ("synthetic_offer.pdf", pdf_bytes, "application/pdf")})
    assert resp.status_code == 200
    data = resp.json()
    assert data["derived_hourly_wage"] == 18_660
    assert data["verdict"] == "ALLOW"
    assert data["stored_on_disk"] is False
    assert "EMAIL" in data["redacted_pii_types"]
    assert "fake@example.com" not in data["redacted_preview"]
    assert "18660" in data["suggested_prompt_ja"]

    # Invalid non-PDF file rejected cleanly
    bad = client.post("/api/upload-contract", files={"file": ("note.txt", b"not a pdf", "text/plain")})
    assert bad.status_code == 400
    assert bad.json()["error_code"] == "INVALID_PDF"

    # Empty-text scanned PDF raises SCANNED_PDF_UNSUPPORTED
    blank_pdf = _make_minimal_ascii_pdf("")
    with pytest.raises(ContractParseError) as exc:
        parse_contract_pdf(blank_pdf)
    assert exc.value.code == "SCANNED_PDF_UNSUPPORTED"
