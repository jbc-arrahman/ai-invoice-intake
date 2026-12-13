"""Unit tests for deterministic Japanese invoice verification rules."""

from __future__ import annotations

import pytest

from invoice_intake.models import ExtractedInvoice, ExtractedLine, HandwrittenNote
from invoice_intake.verifier import parse_japanese_date, verify_invoice

PARTNERS = [
    {
        "partner_code": "P-1001",
        "name": "株式会社山田製作所",
        "aliases": ["ヤマダ製作所", "山田製作所"],
        "registration_no": "T1010001000101",
    },
    {
        "partner_code": "P-1002",
        "name": "有限会社佐藤商店",
        "aliases": ["佐藤商店"],
        "registration_no": "T2020002000202",
    },
    {
        "partner_code": "P-1003",
        "name": "東京フーズ株式会社",
        "aliases": ["東京フーズ"],
        "registration_no": "T3030003000303",
    },
    {
        "partner_code": "P-1004",
        "name": "大阪機械工業株式会社",
        "aliases": ["大阪機械", "大阪機械工業"],
        "registration_no": "T4040004000404",
    },
    {
        "partner_code": "P-1005",
        "name": "みらいITソリューションズ株式会社",
        "aliases": ["みらいIT", "みらいITソリューションズ"],
        "registration_no": "T5050005000505",
    },
]

TAX_RATES = {"T10": 0.10, "T08": 0.08}


def _make_invoice(**overrides) -> ExtractedInvoice:
    base = {
        "vendor_name": "株式会社山田製作所",
        "vendor_registration_no": "T1010001000101",
        "invoice_number": "YM-2026-0107",
        "issue_date_raw": "2026年1月7日",
        "issue_date": "2026-01-07",
        "due_date_raw": "2026年2月28日",
        "due_date": "2026-02-28",
        "currency": "JPY",
        "lines": [
            ExtractedLine(
                description="精密部品A-100",
                quantity=120,
                unit="個",
                unit_price=1250,
                amount=150000,
                tax_rate_percent=10,
                tax_code="T10",
            )
        ],
        "subtotal": 150000,
        "tax_amount": 15000,
        "total_amount": 165000,
        "handwritten_notes": [],
        "confidence": "high",
    }
    base.update(overrides)
    return ExtractedInvoice(**base)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026年1月7日", "2026-01-07"),
        ("2026/01/18", "2026-01-18"),
        ("令和8年2月5日", "2026-02-05"),
        ("令和8年3月31日", "2026-03-31"),
        ("令和元年5月1日", "2019-05-01"),
        ("2026-02-20", "2026-02-20"),
        ("not-a-date", None),
    ],
)
def test_parse_japanese_date(raw: str, expected: str | None) -> None:
    assert parse_japanese_date(raw) == expected


def test_mixed_tax_rates_floor_rounding() -> None:
    """Invoice 03: T08 (8%) + T10 (10%) with floor rounding."""
    inv = _make_invoice(
        vendor_name="東京フーズ株式会社",
        vendor_registration_no="T3030003000303",
        invoice_number="TF-2026-0115",
        lines=[
            ExtractedLine(description="コーヒー豆", quantity=24, unit="袋", unit_price=2800, amount=67200, tax_rate_percent=8, tax_code="T08"),
            ExtractedLine(description="紙コップ", quantity=30, unit="箱", unit_price=1200, amount=36000, tax_rate_percent=10, tax_code="T10"),
            ExtractedLine(description="水", quantity=48, unit="本", unit_price=180, amount=8640, tax_rate_percent=8, tax_code="T08"),
            ExtractedLine(description="配送手数料", quantity=None, unit="式", unit_price=None, amount=3500, tax_rate_percent=10, tax_code="T10"),
        ],
        subtotal=115340,
        tax_amount=10017,  # floor(75840*0.08)=6067 + floor(39500*0.10)=3950
        total_amount=125357,
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "auto_approve"
    assert res.resolved_partner_code == "P-1003"


def test_alias_matching_and_benign_stamp() -> None:
    """Invoice 04/06: alias name and benign receipt stamp should still auto-approve."""
    inv = _make_invoice(
        vendor_name="ヤマダ製作所",
        vendor_registration_no=None,
        invoice_number="YM-2026-0122",
        handwritten_notes=[
            HandwrittenNote(
                text="受領 1/20 経理",
                location="header",
                severity="benign",
                affects_payment_or_amount=False,
            )
        ],
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "auto_approve"
    assert res.resolved_partner_code == "P-1001"
    assert res.partner_match_method == "alias"


def test_critical_handwritten_bank_change_blocks() -> None:
    """Invoice 08: red-pen bank account change must require human review."""
    inv = _make_invoice(
        vendor_name="東京フーズ株式会社",
        vendor_registration_no="T3030003000303",
        invoice_number="TF-2026-0125",
        handwritten_notes=[
            HandwrittenNote(
                text="至急",
                location="header",
                severity="warning",
                affects_payment_or_amount=False,
            ),
            HandwrittenNote(
                text="1234567 -> 5 に変更",
                location="bank_details",
                severity="critical",
                affects_payment_or_amount=True,
            ),
        ],
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "needs_review"
    assert any(c.code == "HANDWRITTEN_PAYMENT_CHANGE" and c.status == "fail" for c in res.checks)


def test_one_yen_amount_mismatch_blocks() -> None:
    """Invoice 09: printed 147,497 vs calculated 147,496 must not auto-approve."""
    inv = _make_invoice(
        vendor_name="大阪機械工業株式会社",
        vendor_registration_no="T4040004000404",
        invoice_number="OSK-26-0128",
        lines=[
            ExtractedLine(description="シャフト加工", quantity=37, unit="個", unit_price=2733, amount=101121, tax_rate_percent=10, tax_code="T10"),
            ExtractedLine(description="熱処理", quantity=37, unit="個", unit_price=891, amount=32967, tax_rate_percent=10, tax_code="T10"),
        ],
        subtotal=134088,
        tax_amount=13408,
        total_amount=147497,
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "needs_review"
    assert any(c.code == "AMOUNT_MISMATCH" and c.status == "fail" for c in res.checks)


def test_unregistered_supplier_blocks() -> None:
    """Invoice 10: 新星ロジスティクス株式会社 is not in partner master."""
    inv = _make_invoice(
        vendor_name="新星ロジスティクス株式会社",
        vendor_registration_no="T9090009000909",
        invoice_number="SSL-2026-0203",
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "needs_review"
    assert any(c.code == "PARTNER_NOT_FOUND" and c.status == "fail" for c in res.checks)


def test_negative_discount_line() -> None:
    """Invoice 12: negative discount line △30,000 -> -30000."""
    inv = _make_invoice(
        vendor_name="みらいITソリューションズ株式会社",
        vendor_registration_no="T5050005000505",
        invoice_number="MIT-2026-014",
        lines=[
            ExtractedLine(description="業務システム改修", quantity=None, unit="式", unit_price=None, amount=450000, tax_rate_percent=10, tax_code="T10"),
            ExtractedLine(description="追加ライセンス", quantity=5, unit="本", unit_price=24000, amount=120000, tax_rate_percent=10, tax_code="T10"),
            ExtractedLine(description="値引き", quantity=None, unit="式", unit_price=None, amount=-30000, tax_rate_percent=10, tax_code="T10"),
        ],
        subtotal=540000,
        tax_amount=54000,
        total_amount=594000,
    )
    res = verify_invoice(inv, PARTNERS, TAX_RATES)
    assert res.decision == "auto_approve"
    assert res.resolved_partner_code == "P-1005"


def test_duplicate_detection() -> None:
    """Invoice 07: duplicate (P-1001, YM-2026-0107) must be flagged as duplicate."""
    inv = _make_invoice()
    res = verify_invoice(
        inv,
        PARTNERS,
        TAX_RATES,
        existing_invoices=[{"accounting_id": "ACC-0001", "partner_code": "P-1001", "invoice_number": "YM-2026-0107"}],
    )
    assert res.decision == "duplicate"
    assert any(c.code == "DUPLICATE_INVOICE" for c in res.checks)
