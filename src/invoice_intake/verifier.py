"""Deterministic verification engine for extracted Japanese invoices."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from typing import Any

from invoice_intake.models import (
    ExtractedInvoice,
    VerificationCheck,
    VerificationResult,
)

ERA_OFFSETS = {
    "令和": 2018,
    "平成": 1988,
    "昭和": 1925,
}

WAREKI_PATTERN = re.compile(
    r"^(令和|平成|昭和)\s*(元|\d{1,2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$"
)
KANJI_DATE_PATTERN = re.compile(r"^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$")
SLASH_DASH_PATTERN = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$")


def _norm_text(value: str | None) -> str:
    """Normalize Japanese/ASCII text with NFKC and strip all whitespace."""
    if not value:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def parse_japanese_date(raw: str | None) -> str | None:
    """Parse Japanese Wareki, kanji, slash, or ISO dates into YYYY-MM-DD."""
    if not raw:
        return None
    cleaned = unicodedata.normalize("NFKC", raw).strip()

    m = WAREKI_PATTERN.match(cleaned)
    if m:
        era, year_str, month_str, day_str = m.groups()
        era_year = 1 if year_str == "元" else int(year_str)
        year = ERA_OFFSETS[era] + era_year
        return date(year, int(month_str), int(day_str)).isoformat()

    m = KANJI_DATE_PATTERN.match(cleaned)
    if m:
        year, month, day = map(int, m.groups())
        return date(year, month, day).isoformat()

    m = SLASH_DASH_PATTERN.match(cleaned)
    if m:
        year, month, day = map(int, m.groups())
        return date(year, month, day).isoformat()

    return None


def match_partner(
    vendor_name: str,
    registration_no: str | None,
    partners: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    """Match an invoice supplier to the partner master in priority order."""
    norm_reg = _norm_text(registration_no).upper()
    if norm_reg:
        for p in partners:
            if _norm_text(p.get("registration_no")).upper() == norm_reg:
                return p, "registration_no"

    norm_name = _norm_text(vendor_name)
    if norm_name:
        for p in partners:
            if _norm_text(p.get("name")) == norm_name:
                return p, "name"
        for p in partners:
            for alias in p.get("aliases", []):
                if _norm_text(alias) == norm_name:
                    return p, "alias"

    return None, None


def build_api_payload(
    extracted: ExtractedInvoice,
    partner_code: str,
    issue_date_iso: str,
    due_date_iso: str,
) -> dict[str, Any]:
    """Build a payload matching POST /invoices schema."""
    return {
        "partner_code": partner_code,
        "invoice_number": extracted.invoice_number.strip(),
        "issue_date": issue_date_iso,
        "due_date": due_date_iso,
        "currency": "JPY",
        "lines": [
            {
                "description": line.description.strip(),
                "quantity": line.quantity,
                "unit": (line.unit or "式").strip(),
                "unit_price": line.unit_price,
                "amount": line.amount,
                "tax_code": line.tax_code,
            }
            for line in extracted.lines
        ],
        "subtotal": extracted.subtotal,
        "tax_amount": extracted.tax_amount,
        "total_amount": extracted.total_amount,
    }


def verify_invoice(
    extracted: ExtractedInvoice,
    partners: list[dict[str, Any]],
    tax_rates: dict[str, float],
    existing_invoices: list[dict[str, Any]] | None = None,
) -> VerificationResult:
    """Run all deterministic checks on an ExtractedInvoice."""
    checks: list[VerificationCheck] = []
    blocking_reasons: list[str] = []
    existing = existing_invoices or []

    # 1. Date parsing & ordering
    parsed_issue = parse_japanese_date(extracted.issue_date_raw) or parse_japanese_date(extracted.issue_date)
    parsed_due = parse_japanese_date(extracted.due_date_raw) or parse_japanese_date(extracted.due_date)

    if not parsed_issue or not parsed_due:
        msg = f"Invalid or unparseable dates (issue={extracted.issue_date_raw!r}, due={extracted.due_date_raw!r})"
        checks.append(
            VerificationCheck(
                name="date_format",
                status="fail",
                code="INVALID_DATE",
                message=msg,
                details={"issue_raw": extracted.issue_date_raw, "due_raw": extracted.due_date_raw},
            )
        )
        blocking_reasons.append(msg)
    else:
        if parsed_issue != extracted.issue_date or parsed_due != extracted.due_date:
            checks.append(
                VerificationCheck(
                    name="date_format",
                    status="warning",
                    code="DATE_NORMALIZED_BY_PARSER",
                    message=(
                        f"Deterministic parser normalized dates to issue={parsed_issue}, due={parsed_due} "
                        f"(LLM had issue={extracted.issue_date}, due={extracted.due_date})."
                    ),
                )
            )
        if date.fromisoformat(parsed_due) < date.fromisoformat(parsed_issue):
            msg = f"Due date ({parsed_due}) precedes issue date ({parsed_issue})."
            checks.append(
                VerificationCheck(
                    name="date_order",
                    status="fail",
                    code="DUE_DATE_BEFORE_ISSUE_DATE",
                    message=msg,
                )
            )
            blocking_reasons.append(msg)
        else:
            checks.append(
                VerificationCheck(
                    name="date_order",
                    status="pass",
                    code="DATES_VALID",
                    message=f"Dates valid: issue={parsed_issue}, due={parsed_due}.",
                )
            )

    # 2. Partner master matching
    partner, match_method = match_partner(
        extracted.vendor_name, extracted.vendor_registration_no, partners
    )
    resolved_partner_code = partner["partner_code"] if partner else None
    resolved_partner_name = partner["name"] if partner else None

    if not partner:
        msg = (
            f"Supplier '{extracted.vendor_name}' "
            f"(reg: {extracted.vendor_registration_no or 'none'}) is not in the partner master."
        )
        checks.append(
            VerificationCheck(
                name="partner_match",
                status="fail",
                code="PARTNER_NOT_FOUND",
                message=msg,
                details={
                    "vendor_name": extracted.vendor_name,
                    "registration_no": extracted.vendor_registration_no,
                },
            )
        )
        blocking_reasons.append(msg)
    else:
        checks.append(
            VerificationCheck(
                name="partner_match",
                status="pass",
                code="PARTNER_MATCHED",
                message=f"Matched {resolved_partner_code} ({resolved_partner_name}) via {match_method}.",
                details={"partner_code": resolved_partner_code, "method": match_method},
            )
        )

    # 3. Line items, tax codes, and arithmetic verification
    if not extracted.lines:
        msg = "Invoice has no line items."
        checks.append(
            VerificationCheck(name="line_items", status="fail", code="NO_LINES", message=msg)
        )
        blocking_reasons.append(msg)
    else:
        unknown_codes = sorted(
            {line.tax_code for line in extracted.lines if line.tax_code not in tax_rates}
        )
        if unknown_codes:
            msg = f"Unknown tax code(s): {', '.join(unknown_codes)}"
            checks.append(
                VerificationCheck(
                    name="tax_codes",
                    status="fail",
                    code="UNKNOWN_TAX_CODE",
                    message=msg,
                )
            )
            blocking_reasons.append(msg)
        else:
            checks.append(
                VerificationCheck(
                    name="tax_codes",
                    status="pass",
                    code="TAX_CODES_VALID",
                    message=f"All {len(extracted.lines)} line(s) use valid tax codes.",
                )
            )

        line_math_errors: list[dict[str, Any]] = []
        for idx, line in enumerate(extracted.lines):
            if line.quantity is not None and line.unit_price is not None:
                expected_line_amt = line.quantity * line.unit_price
                if expected_line_amt != line.amount:
                    line_math_errors.append(
                        {
                            "line": idx + 1,
                            "description": line.description,
                            "expected": expected_line_amt,
                            "printed": line.amount,
                        }
                    )
        if line_math_errors:
            msg = f"Line quantity * unit_price mismatch on {len(line_math_errors)} line(s)."
            checks.append(
                VerificationCheck(
                    name="line_math",
                    status="fail",
                    code="LINE_AMOUNT_MISMATCH",
                    message=msg,
                    details={"errors": line_math_errors},
                )
            )
            blocking_reasons.append(msg)
        else:
            checks.append(
                VerificationCheck(
                    name="line_math",
                    status="pass",
                    code="LINE_MATH_OK",
                    message="All line quantities and unit prices match line amounts.",
                )
            )

        expected_subtotal = sum(line.amount for line in extracted.lines)
        subtotal_by_code: dict[str, int] = {}
        for line in extracted.lines:
            if line.tax_code in tax_rates:
                subtotal_by_code[line.tax_code] = subtotal_by_code.get(line.tax_code, 0) + line.amount

        tax_by_code = {
            code: math.floor(sub * tax_rates[code])
            for code, sub in subtotal_by_code.items()
        }
        expected_tax = sum(tax_by_code.values())
        expected_total = expected_subtotal + expected_tax

        math_mismatches: dict[str, Any] = {}
        if extracted.subtotal != expected_subtotal:
            math_mismatches["subtotal"] = {
                "printed": extracted.subtotal,
                "expected": expected_subtotal,
            }
        if extracted.tax_amount != expected_tax:
            math_mismatches["tax_amount"] = {
                "printed": extracted.tax_amount,
                "expected": expected_tax,
                "by_code": tax_by_code,
            }
        if extracted.total_amount != expected_total:
            math_mismatches["total_amount"] = {
                "printed": extracted.total_amount,
                "expected": expected_total,
            }

        if math_mismatches:
            msg = (
                f"Arithmetic mismatch: printed total={extracted.total_amount:,} JPY, "
                f"recalculated={expected_total:,} JPY "
                f"(subtotal {extracted.subtotal:,} vs {expected_subtotal:,}, "
                f"tax {extracted.tax_amount:,} vs {expected_tax:,})."
            )
            checks.append(
                VerificationCheck(
                    name="totals_math",
                    status="fail",
                    code="AMOUNT_MISMATCH",
                    message=msg,
                    details=math_mismatches,
                )
            )
            blocking_reasons.append(msg)
        else:
            checks.append(
                VerificationCheck(
                    name="totals_math",
                    status="pass",
                    code="TOTALS_MATCH",
                    message=(
                        f"Subtotal ({expected_subtotal:,}), tax ({expected_tax:,}), "
                        f"and total ({expected_total:,} JPY) verified."
                    ),
                    details={"tax_by_code": tax_by_code},
                )
            )

    # 4. Duplicate check
    is_duplicate = False
    if resolved_partner_code:
        dup_match = next(
            (
                inv
                for inv in existing
                if inv.get("partner_code") == resolved_partner_code
                and inv.get("invoice_number") == extracted.invoice_number.strip()
            ),
            None,
        )
        if dup_match:
            is_duplicate = True
            msg = (
                f"Duplicate invoice: {extracted.invoice_number} for {resolved_partner_code} "
                f"is already registered (accounting_id={dup_match.get('accounting_id', 'existing')})."
            )
            checks.append(
                VerificationCheck(
                    name="duplicate_check",
                    status="fail",
                    code="DUPLICATE_INVOICE",
                    message=msg,
                    details={"existing": dup_match},
                )
            )
            blocking_reasons.append(msg)
        else:
            checks.append(
                VerificationCheck(
                    name="duplicate_check",
                    status="pass",
                    code="NO_DUPLICATE",
                    message="Not previously registered for this supplier.",
                )
            )

    # 5. Handwritten notes & confidence gate
    critical_notes = [
        n
        for n in extracted.handwritten_notes
        if n.severity == "critical" or n.affects_payment_or_amount
    ]
    benign_or_warn = [
        n
        for n in extracted.handwritten_notes
        if n not in critical_notes
    ]
    if critical_notes:
        texts = "; ".join(f"{n.text} ({n.location})" for n in critical_notes)
        msg = f"Critical handwritten payment/amount modification detected: {texts}"
        checks.append(
            VerificationCheck(
                name="handwritten_annotations",
                status="fail",
                code="HANDWRITTEN_PAYMENT_CHANGE",
                message=msg,
                details={"notes": [n.model_dump() for n in critical_notes]},
            )
        )
        blocking_reasons.append(msg)
    elif benign_or_warn:
        texts = "; ".join(f"{n.text} ({n.severity})" for n in benign_or_warn)
        checks.append(
            VerificationCheck(
                name="handwritten_annotations",
                status="warning",
                code="BENIGN_ANNOTATION",
                message=f"Non-blocking stamp/note logged: {texts}",
                details={"notes": [n.model_dump() for n in benign_or_warn]},
            )
        )
    else:
        checks.append(
            VerificationCheck(
                name="handwritten_annotations",
                status="pass",
                code="NO_HANDWRITTEN_EDITS",
                message="No handwritten modifications detected.",
            )
        )

    if extracted.confidence == "low":
        msg = f"Low extraction confidence: {extracted.extraction_notes or 'scan legibility issue'}."
        checks.append(
            VerificationCheck(
                name="extraction_confidence",
                status="fail",
                code="LOW_CONFIDENCE",
                message=msg,
            )
        )
        blocking_reasons.append(msg)
    else:
        checks.append(
            VerificationCheck(
                name="extraction_confidence",
                status="pass" if extracted.confidence == "high" else "warning",
                code="CONFIDENCE_OK",
                message=f"Extraction confidence: {extracted.confidence}.",
            )
        )

    normalized_payload = None
    if parsed_issue and parsed_due:
        normalized_payload = build_api_payload(
            extracted=extracted,
            partner_code=resolved_partner_code or "",
            issue_date_iso=parsed_issue,
            due_date_iso=parsed_due,
        )

    if is_duplicate:
        decision = "duplicate"
    elif blocking_reasons:
        decision = "needs_review"
    else:
        decision = "auto_approve"

    return VerificationResult(
        decision=decision,
        resolved_partner_code=resolved_partner_code,
        resolved_partner_name=resolved_partner_name,
        partner_match_method=match_method,
        checks=checks,
        normalized_payload=normalized_payload,
        blocking_reasons=blocking_reasons,
    )
