"""Pydantic v2 domain models for invoice extraction, verification, and persistence."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class HandwrittenNote(BaseModel):
    """Any handwritten text, stamp, strikethrough, or manual annotation on the invoice."""

    text: str = Field(description="Transcribed text of the handwritten note or stamp.")
    location: str = Field(
        description="Where on the invoice the note appears (e.g. 'header', 'bank_details', 'line_items')."
    )
    severity: Literal["benign", "warning", "critical"] = Field(
        description=(
            "'benign' for routine internal receipt stamps (e.g. 受領 1/20 経理); "
            "'warning' for urgent/informational notes (e.g. 至急); "
            "'critical' for handwritten changes to bank details, amounts, dates, or vendor info."
        )
    )
    affects_payment_or_amount: bool = Field(
        description="True if the annotation alters bank transfer details, payment instructions, amounts, or dates."
    )


class ExtractedLine(BaseModel):
    """A single line item extracted from an invoice."""

    description: str = Field(description="Item or service description (品名・摘要).")
    quantity: int | None = Field(
        default=None,
        description="Integer quantity if printed; null for lump-sum (式) or fee lines without quantity.",
    )
    unit: str = Field(
        default="式",
        description="Unit string (e.g. '個', '箱', '式', '本', '時間', 'セット'). Default '式' if blank.",
    )
    unit_price: int | None = Field(
        default=None,
        description="Integer unit price in JPY if printed; null if omitted.",
    )
    amount: int = Field(
        description="Line amount in JPY as an integer. Negative for discounts (e.g. △30,000 -> -30000)."
    )
    tax_rate_percent: int | None = Field(
        default=10,
        description="Tax rate percent (e.g. 10 or 8) printed on the line or implied by the invoice.",
    )
    tax_code: Literal["T10", "T08"] = Field(
        default="T10",
        description="Accounting tax code: 'T10' for 10% standard rate, 'T08' for 8% reduced rate.",
    )


class ExtractedInvoice(BaseModel):
    """Structured data extracted by Gemini Vision from a Japanese invoice."""

    vendor_name: str = Field(description="Issuing supplier/company name printed on the invoice.")
    vendor_registration_no: str | None = Field(
        default=None,
        description="Qualified invoice issuer registration number (登録番号, e.g. T1010001000101).",
    )
    invoice_number: str = Field(description="Invoice number (請求書番号).")
    issue_date_raw: str = Field(
        description="Issue date literally as printed (e.g. '2026年1月7日', '令和8年2月5日')."
    )
    issue_date: str = Field(description="Normalized issue date in YYYY-MM-DD format.")
    due_date_raw: str = Field(
        description="Payment due date literally as printed (お支払期日)."
    )
    due_date: str = Field(description="Normalized due date in YYYY-MM-DD format.")
    currency: str = Field(default="JPY", description="Currency code, normally 'JPY'.")
    lines: list[ExtractedLine] = Field(
        description="All line items across all pages of the invoice, in printed order."
    )
    subtotal: int = Field(description="Subtotal (小計) literally as printed, as an integer in JPY.")
    tax_amount: int = Field(
        description="Total consumption tax (消費税) literally as printed, as an integer in JPY."
    )
    total_amount: int = Field(
        description="Grand total (合計 / 御請求金額) literally as printed, as an integer in JPY."
    )
    bank_details_raw: str | None = Field(
        default=None,
        description="Printed bank transfer details (お振込先) if present.",
    )
    handwritten_notes: list[HandwrittenNote] = Field(
        default_factory=list,
        description="All handwritten notes, stamps, strikethroughs, or manual edits detected.",
    )
    confidence: Literal["high", "medium", "low"] = Field(
        default="high",
        description="Overall extraction confidence based on scan legibility and completeness.",
    )
    extraction_notes: str | None = Field(
        default=None,
        description="Any ambiguities, smudges, or layout quirks noticed during extraction.",
    )


class VerificationCheck(BaseModel):
    """Result of one deterministic verification rule."""

    name: str
    status: Literal["pass", "warning", "fail"]
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class VerificationResult(BaseModel):
    """Aggregated deterministic verification outcome."""

    decision: Literal["auto_approve", "needs_review", "duplicate"]
    resolved_partner_code: str | None = None
    resolved_partner_name: str | None = None
    partner_match_method: str | None = None
    checks: list[VerificationCheck] = Field(default_factory=list)
    normalized_payload: dict[str, Any] | None = None
    blocking_reasons: list[str] = Field(default_factory=list)


class TokenUsage(BaseModel):
    """Token counts and estimated USD cost for an LLM extraction call."""

    model: str
    prompt_tokens: int = 0
    candidates_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    cached: bool = False


class AuditEvent(BaseModel):
    """Immutable audit log entry for an invoice's lifecycle."""

    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    actor: str
    action: str
    note: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


InvoiceStatus = Literal[
    "pending",
    "auto_registered",
    "needs_review",
    "duplicate",
    "approved_registered",
    "rejected",
    "error",
]


class InvoiceRecord(BaseModel):
    """Persisted state of an invoice in the intake pipeline."""

    id: str
    filename: str
    file_path: str
    file_hash: str
    status: InvoiceStatus = "pending"
    extracted: ExtractedInvoice | None = None
    verification: VerificationResult | None = None
    accounting_response: dict[str, Any] | None = None
    accounting_id: str | None = None
    usage: TokenUsage | None = None
    elapsed_ms: int = 0
    reviewer_note: str | None = None
    error_message: str | None = None
    audit_log: list[AuditEvent] = Field(default_factory=list)
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
