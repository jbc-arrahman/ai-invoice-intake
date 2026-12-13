"""HTTP client for the existing Accounting System API."""

from __future__ import annotations

import os
from typing import Any

import httpx


class AccountingAPIError(Exception):
    """Raised when the accounting API returns an HTTP or envelope error."""

    def __init__(self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(f"[{status_code}] {code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


class AccountingClient:
    """Thin wrapper around the Accounting System REST API."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = (base_url or os.getenv("ACCOUNTING_API_URL", "http://localhost:8080")).rstrip("/")
        self.api_key = api_key or os.getenv("ACCOUNTING_API_KEY", "demo-key-1234")
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
            resp = client.request(method, path, headers=self._headers(), json=json_body)
        try:
            body = resp.json()
        except Exception as exc:
            raise AccountingAPIError(resp.status_code, "INVALID_RESPONSE", f"Non-JSON response: {resp.text}") from exc

        if not body.get("success", False):
            err = body.get("error") or {}
            raise AccountingAPIError(
                status_code=resp.status_code,
                code=err.get("code", "UNKNOWN_ERROR"),
                message=err.get("message", resp.text),
                details=err.get("details"),
            )
        return body

    def health(self) -> dict[str, Any]:
        """Check accounting API liveness (no auth required)."""
        with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
            resp = client.get("/health")
        resp.raise_for_status()
        return resp.json().get("data", {})

    def list_partners(self) -> list[dict[str, Any]]:
        """Fetch supplier master list from GET /partners."""
        return self._request("GET", "/partners")["data"]["partners"]

    def list_tax_codes(self) -> list[dict[str, Any]]:
        """Fetch valid tax codes from GET /tax-codes."""
        return self._request("GET", "/tax-codes")["data"]["tax_codes"]

    def list_invoices(self) -> list[dict[str, Any]]:
        """Fetch already-registered invoices from GET /invoices."""
        return self._request("GET", "/invoices")["data"]["invoices"]

    def register_invoice(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Register an invoice via POST /invoices."""
        return self._request("POST", "/invoices", json_body=payload)["data"]

    def delete_all_invoices(self) -> int:
        """Clear all registered invoices via DELETE /invoices (demo reset)."""
        return self._request("DELETE", "/invoices")["data"]["removed"]
