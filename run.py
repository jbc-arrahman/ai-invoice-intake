"""Single-command launcher for the Accounting API, Web Review UI, and CLI batch mode."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

# Ensure src/ is on sys.path when running directly
ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

load_dotenv(ROOT_DIR / ".env")


def _wait_for_accounting_api(base_url: str, timeout_s: float = 10.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{base_url}/health", timeout=1.0)
            if resp.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Accounting API at {base_url} did not become healthy within {timeout_s}s")


def _start_accounting_api() -> subprocess.Popen[bytes] | None:
    base_url = os.getenv("ACCOUNTING_API_URL", "http://localhost:8080").rstrip("/")
    try:
        if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
            print(f"[launcher] Accounting API already running at {base_url}")
            return None
    except Exception:
        pass

    print("[launcher] Starting accounting_api.py on http://localhost:8080 ...")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT_DIR / "accounting_api.py")],
        cwd=str(ROOT_DIR),
    )
    _wait_for_accounting_api(base_url)
    print(f"[launcher] Accounting API healthy at {base_url}")
    return proc


def run_cli(force: bool = False) -> int:
    """Run headless batch processing across invoices/ and print a summary table."""
    from invoice_intake.pipeline import InvoicePipeline

    proc = _start_accounting_api()
    try:
        pipe = InvoicePipeline()
        records = pipe.process_directory(ROOT_DIR / "invoices", force=force)
        print("\n=== Invoice Intake Summary ===")
        print(f"{'File':<16} {'Status':<20} {'Partner':<10} {'Invoice #':<16} {'Total JPY':>10}  {'Notes'}")
        print("-" * 100)
        for r in records:
            partner = (r.verification.resolved_partner_code if r.verification else None) or "-"
            inv_no = (r.extracted.invoice_number if r.extracted else None) or "-"
            total = f"{r.extracted.total_amount:,}" if r.extracted else "-"
            note = (
                "; ".join(r.verification.blocking_reasons)
                if r.verification and r.verification.blocking_reasons
                else (r.accounting_id or r.error_message or "OK")
            )
            print(f"{r.filename:<16} {r.status:<20} {partner:<10} {inv_no:<16} {total:>10}  {note}")
        return 0
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=5)


def run_server() -> None:
    """Launch Accounting API + FastAPI Review UI together."""
    import uvicorn

    proc = _start_accounting_api()
    port = int(os.getenv("APP_PORT", "8000"))

    def _cleanup(*_args: object) -> None:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        sys.exit(0)

    signal.signal(signal.SIGINT, _cleanup)
    signal.signal(signal.SIGTERM, _cleanup)

    print(f"[launcher] Starting Review Console at http://localhost:{port}")
    try:
        uvicorn.run("invoice_intake.app:app", host="0.0.0.0", port=port, log_level="info")
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Invoice Intake & Review Console")
    parser.add_argument("--cli", action="store_true", help="Run headless batch intake and exit")
    parser.add_argument("--force", action="store_true", help="Bypass extraction cache")
    args = parser.parse_args()

    if args.cli:
        raise SystemExit(run_cli(force=args.force))
    run_server()


if __name__ == "__main__":
    main()
