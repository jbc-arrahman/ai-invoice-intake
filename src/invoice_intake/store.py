"""SQLite persistence for invoice intake records and audit trails."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from invoice_intake.models import InvoiceRecord


class InvoiceStore:
    """Thread-safe-per-call SQLite store for InvoiceRecord objects."""

    def __init__(self, db_path: str | Path = "data/intake.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS invoices (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save(self, record: InvoiceRecord) -> None:
        """Insert or update an InvoiceRecord."""
        payload = record.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO invoices (id, filename, status, updated_at, record_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    filename = excluded.filename,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    record_json = excluded.record_json
                """,
                (record.id, record.filename, record.status, record.updated_at, payload),
            )
            conn.commit()

    def get(self, invoice_id: str) -> InvoiceRecord | None:
        """Fetch a single InvoiceRecord by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record_json FROM invoices WHERE id = ?", (invoice_id,)
            ).fetchone()
        if not row:
            return None
        return InvoiceRecord.model_validate_json(row["record_json"])

    def list_all(self) -> list[InvoiceRecord]:
        """Return all stored InvoiceRecord objects sorted by ID."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT record_json FROM invoices ORDER BY id ASC"
            ).fetchall()
        return [InvoiceRecord.model_validate_json(r["record_json"]) for r in rows]

    def find_registered_duplicate(
        self, partner_code: str, invoice_number: str, exclude_id: str | None = None
    ) -> InvoiceRecord | None:
        """Check if another processed record already has the same (partner_code, invoice_number)."""
        for rec in self.list_all():
            if exclude_id and rec.id == exclude_id:
                continue
            if rec.status not in ("auto_registered", "approved_registered"):
                continue
            if not rec.verification:
                continue
            if (
                rec.verification.resolved_partner_code == partner_code
                and rec.extracted
                and rec.extracted.invoice_number == invoice_number
            ):
                return rec
        return None

    def clear(self) -> int:
        """Delete all stored invoice records."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM invoices")
            conn.commit()
            return cur.rowcount

    def export_json(self, path: str | Path) -> None:
        """Dump all records to a readable JSON file."""
        records = [json.loads(r.model_dump_json()) for r in self.list_all()]
        Path(path).write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
