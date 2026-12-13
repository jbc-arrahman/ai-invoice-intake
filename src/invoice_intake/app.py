"""FastAPI backend for the Invoice Intake & Human Review UI."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from invoice_intake.accounting_client import AccountingAPIError, AccountingClient
from invoice_intake.extractor import detect_mime_type
from invoice_intake.pipeline import SUPPORTED_EXTENSIONS, InvoicePipeline
from invoice_intake.store import InvoiceStore

load_dotenv()

STATIC_DIR = Path(__file__).parent / "static"
INVOICES_DIR = Path(os.getenv("INVOICES_DIR", "invoices"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "data/uploads"))


class ApproveRequest(BaseModel):
    payload: dict[str, Any]
    reviewer_note: str = ""


class RejectRequest(BaseModel):
    reviewer_note: str = ""


def create_app(
    pipeline: InvoicePipeline | None = None,
    invoices_dir: Path | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(title="Invoice Intake & Review Console", version="0.1.0")
    pipe = pipeline or InvoicePipeline()
    inv_dir = invoices_dir or INVOICES_DIR

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @app.get("/api/summary")
    def get_summary() -> dict[str, Any]:
        records = pipe.store.list_all()
        counts = {
            "total_processed": len(records),
            "auto_registered": sum(1 for r in records if r.status == "auto_registered"),
            "approved_registered": sum(1 for r in records if r.status == "approved_registered"),
            "needs_review": sum(1 for r in records if r.status == "needs_review"),
            "duplicate": sum(1 for r in records if r.status == "duplicate"),
            "rejected": sum(1 for r in records if r.status == "rejected"),
            "error": sum(1 for r in records if r.status == "error"),
        }
        total_tokens = sum(r.usage.total_tokens for r in records if r.usage)
        total_cost = round(sum(r.usage.estimated_cost_usd for r in records if r.usage), 6)
        avg_ms = int(sum(r.elapsed_ms for r in records) / len(records)) if records else 0

        try:
            api_health = pipe.client.health()
            api_ok = True
        except Exception as exc:
            api_health = {"error": str(exc)}
            api_ok = False

        available_files = (
            sorted(
                p.name
                for p in inv_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            )
            if inv_dir.exists()
            else []
        )

        return {
            "counts": counts,
            "total_tokens": total_tokens,
            "total_cost_usd": total_cost,
            "avg_elapsed_ms": avg_ms,
            "accounting_api_ok": api_ok,
            "accounting_api_health": api_health,
            "available_sample_files": available_files,
        }

    @app.get("/api/partners")
    def get_partners() -> list[dict[str, Any]]:
        try:
            return pipe.client.list_partners()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Accounting API error: {exc}") from exc

    @app.get("/api/invoices")
    def list_invoices() -> list[dict[str, Any]]:
        return [r.model_dump() for r in pipe.store.list_all()]

    @app.post("/api/invoices/process-all")
    def process_all(force: bool = False) -> dict[str, Any]:
        if not inv_dir.exists():
            raise HTTPException(status_code=404, detail=f"Directory not found: {inv_dir}")
        records = pipe.process_directory(inv_dir, force=force)
        return {
            "processed": len(records),
            "records": [r.model_dump() for r in records],
        }

    @app.post("/api/invoices/upload")
    async def upload_invoice(file: UploadFile = File(...)) -> dict[str, Any]:
        if not file.filename:
            raise HTTPException(status_code=400, detail="Missing filename")
        suffix = Path(file.filename).suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{suffix}'. Supported: {sorted(SUPPORTED_EXTENSIONS)}",
            )
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        dest = UPLOAD_DIR / Path(file.filename).name
        dest.write_bytes(await file.read())
        record = pipe.process_invoice(dest, force=False)
        return record.model_dump()

    @app.get("/api/invoices/{invoice_id}")
    def get_invoice(invoice_id: str) -> dict[str, Any]:
        record = pipe.store.get(invoice_id)
        if not record:
            raise HTTPException(status_code=404, detail="Invoice not found")
        return record.model_dump()

    @app.get("/api/invoices/{invoice_id}/file")
    def get_invoice_file(invoice_id: str) -> FileResponse:
        record = pipe.store.get(invoice_id)
        if not record:
            raise HTTPException(status_code=404, detail="Invoice not found")
        path = Path(record.file_path)
        if not path.exists():
            raise HTTPException(status_code=404, detail="Source file missing on disk")
        return FileResponse(path, media_type=detect_mime_type(path))

    @app.post("/api/invoices/{invoice_id}/approve")
    def approve_invoice(invoice_id: str, body: ApproveRequest) -> dict[str, Any]:
        try:
            record = pipe.approve_and_register(
                invoice_id=invoice_id,
                payload=body.payload,
                reviewer_note=body.reviewer_note,
            )
            return record.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except AccountingAPIError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message, "details": exc.details},
            ) from exc

    @app.post("/api/invoices/{invoice_id}/reject")
    def reject_invoice(invoice_id: str, body: RejectRequest) -> dict[str, Any]:
        try:
            record = pipe.reject_invoice(invoice_id=invoice_id, reviewer_note=body.reviewer_note)
            return record.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/accounting/invoices")
    def list_accounting_invoices() -> list[dict[str, Any]]:
        try:
            return pipe.client.list_invoices()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Accounting API error: {exc}") from exc

    @app.post("/api/reset")
    def reset_demo() -> dict[str, Any]:
        removed_local = pipe.store.clear()
        removed_api = 0
        try:
            removed_api = pipe.client.delete_all_invoices()
        except Exception:
            pass
        return {"removed_local": removed_local, "removed_api": removed_api}

    return app


app = create_app()
