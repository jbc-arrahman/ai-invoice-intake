"""End-to-end invoice intake pipeline orchestrator."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from invoice_intake.accounting_client import AccountingAPIError, AccountingClient
from invoice_intake.extractor import GeminiInvoiceExtractor, compute_file_hash
from invoice_intake.models import AuditEvent, InvoiceRecord
from invoice_intake.store import InvoiceStore
from invoice_intake.verifier import verify_invoice

SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class InvoicePipeline:
    """Coordinates extraction, deterministic verification, and accounting registration."""

    def __init__(
        self,
        extractor: GeminiInvoiceExtractor | None = None,
        client: AccountingClient | None = None,
        store: InvoiceStore | None = None,
    ) -> None:
        self.extractor = extractor or GeminiInvoiceExtractor()
        self.client = client or AccountingClient()
        self.store = store or InvoiceStore()

    def _fetch_master_data(self) -> tuple[list[dict[str, Any]], dict[str, float], list[dict[str, Any]]]:
        partners = self.client.list_partners()
        tax_codes_raw = self.client.list_tax_codes()
        tax_rates = {tc["tax_code"]: float(tc["rate"]) for tc in tax_codes_raw}
        existing_invoices = self.client.list_invoices()
        return partners, tax_rates, existing_invoices

    def process_invoice(
        self,
        file_path: str | Path,
        force: bool = False,
        auto_register: bool = True,
    ) -> InvoiceRecord:
        """Process a single invoice file end-to-end."""
        path = Path(file_path)
        invoice_id = path.stem
        file_hash = compute_file_hash(path)
        start = time.perf_counter()

        existing_record = self.store.get(invoice_id)
        audit_log = list(existing_record.audit_log) if existing_record else []
        audit_log.append(AuditEvent(actor="pipeline", action="started", note=f"Processing {path.name}"))

        try:
            extracted, usage = self.extractor.extract(path, force=force)
            audit_log.append(
                AuditEvent(
                    actor="gemini",
                    action="extracted",
                    note=f"Extracted {len(extracted.lines)} line(s), total={extracted.total_amount:,} JPY",
                    details=usage.model_dump(),
                )
            )

            partners, tax_rates, existing_invoices = self._fetch_master_data()
            # Also check local store for duplicates in case accounting API was queried before a concurrent write
            verification = verify_invoice(
                extracted=extracted,
                partners=partners,
                tax_rates=tax_rates,
                existing_invoices=existing_invoices,
            )
            audit_log.append(
                AuditEvent(
                    actor="verifier",
                    action="verified",
                    note=f"Decision: {verification.decision}",
                    details={"blocking_reasons": verification.blocking_reasons},
                )
            )

            status = "needs_review"
            accounting_response = None
            accounting_id = None

            if verification.decision == "duplicate":
                status = "duplicate"
            elif verification.decision == "auto_approve" and auto_register and verification.normalized_payload:
                try:
                    resp_data = self.client.register_invoice(verification.normalized_payload)
                    status = "auto_registered"
                    accounting_response = resp_data
                    accounting_id = resp_data.get("accounting_id")
                    audit_log.append(
                        AuditEvent(
                            actor="accounting_api",
                            action="auto_registered",
                            note=f"Registered as {accounting_id}",
                            details=resp_data,
                        )
                    )
                except AccountingAPIError as exc:
                    if exc.code == "DUPLICATE_INVOICE":
                        status = "duplicate"
                        verification.decision = "duplicate"
                        verification.blocking_reasons.append(exc.message)
                        audit_log.append(
                            AuditEvent(
                                actor="accounting_api",
                                action="duplicate_rejected",
                                note=exc.message,
                                details=exc.details,
                            )
                        )
                    else:
                        status = "needs_review"
                        verification.decision = "needs_review"
                        verification.blocking_reasons.append(f"API error [{exc.code}]: {exc.message}")
                        audit_log.append(
                            AuditEvent(
                                actor="accounting_api",
                                action="registration_failed",
                                note=f"[{exc.code}] {exc.message}",
                                details=exc.details,
                            )
                        )

            elapsed_ms = int((time.perf_counter() - start) * 1000)
            record = InvoiceRecord(
                id=invoice_id,
                filename=path.name,
                file_path=str(path),
                file_hash=file_hash,
                status=status,
                extracted=extracted,
                verification=verification,
                accounting_response=accounting_response,
                accounting_id=accounting_id,
                usage=usage,
                elapsed_ms=elapsed_ms,
                audit_log=audit_log,
                updated_at=_now_iso(),
            )
            self.store.save(record)
            return record

        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            audit_log.append(AuditEvent(actor="pipeline", action="error", note=str(exc)))
            record = InvoiceRecord(
                id=invoice_id,
                filename=path.name,
                file_path=str(path),
                file_hash=file_hash,
                status="error",
                elapsed_ms=elapsed_ms,
                error_message=str(exc),
                audit_log=audit_log,
                updated_at=_now_iso(),
            )
            self.store.save(record)
            return record

    def process_directory(
        self, invoices_dir: str | Path = "invoices", force: bool = False
    ) -> list[InvoiceRecord]:
        """Process all supported invoice files in sorted order."""
        directory = Path(invoices_dir)
        files = sorted(
            p for p in directory.iterdir()
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )
        return [self.process_invoice(f, force=force) for f in files]

    def approve_and_register(
        self,
        invoice_id: str,
        payload: dict[str, Any],
        reviewer_note: str = "",
    ) -> InvoiceRecord:
        """Human-approved registration with optional edited payload."""
        record = self.store.get(invoice_id)
        if not record:
            raise ValueError(f"Invoice '{invoice_id}' not found")

        record.audit_log.append(
            AuditEvent(
                actor="human_reviewer",
                action="approved",
                note=reviewer_note or "Approved via Review UI",
                details={"payload": payload},
            )
        )

        resp_data = self.client.register_invoice(payload)
        record.status = "approved_registered"
        record.accounting_response = resp_data
        record.accounting_id = resp_data.get("accounting_id")
        record.reviewer_note = reviewer_note
        if record.verification:
            record.verification.normalized_payload = payload
            record.verification.resolved_partner_code = payload.get("partner_code")
        record.audit_log.append(
            AuditEvent(
                actor="accounting_api",
                action="approved_registered",
                note=f"Registered as {record.accounting_id}",
                details=resp_data,
            )
        )
        record.updated_at = _now_iso()
        self.store.save(record)
        return record

    def reject_invoice(self, invoice_id: str, reviewer_note: str = "") -> InvoiceRecord:
        """Mark an invoice as rejected / held by human reviewer."""
        record = self.store.get(invoice_id)
        if not record:
            raise ValueError(f"Invoice '{invoice_id}' not found")

        record.status = "rejected"
        record.reviewer_note = reviewer_note
        record.audit_log.append(
            AuditEvent(
                actor="human_reviewer",
                action="rejected",
                note=reviewer_note or "Held / rejected by reviewer",
            )
        )
        record.updated_at = _now_iso()
        self.store.save(record)
        return record
