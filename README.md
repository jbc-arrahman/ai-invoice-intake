# Automated Japanese Invoice Intake

An AI-assisted invoice intake pipeline with deterministic accounting verification and a Human-in-the-Loop (HITL) Web Review Console for **Sample Trading Co., Ltd.**

## Quick Start (Single Command)

1. Configure your Gemini API key:
   ```bash
   cp .env.example .env
   # Edit .env and set GEMINI_API_KEY=<your-google-ai-studio-key>
   ```
2. Start both the Accounting System API (`:8080`) and the Web Review Console (`:8000`) with one command:
   ```bash
   ./start.sh
   ```
   Open **http://localhost:8000** in your browser and click **Process All Invoices**.

### Headless CLI Mode
```bash
.venv/bin/python run.py --cli
```

### Run Automated Tests
```bash
.venv/bin/pytest -v
```

## Architecture

```
PDF / JPG Scan (invoices/)
        │
        ▼
Gemini 3.5 Flash-Lite (extractor.py)  ──► SHA-256 JSON cache (data/cache/)
  • Multimodal PDF + image vision
  • Structured JSON schema (temperature=0.0)
  • Literal number extraction (never auto-fixes math)
  • Handwritten note / stamp severity classification
        │
        ▼
Deterministic Verifier (verifier.py)
  • Wareki / Kanji / Slash date parser + ordering check
  • Partner master matching (registration_no → name → aliases)
  • Line math + per-tax-code floor rounding (T10 / T08)
  • Duplicate check against GET /invoices
  • Critical handwritten payment-change & confidence gate
        │
   ┌────┴──────────────────────┐
   ▼                           ▼
auto_approve              needs_review / duplicate
   │                           │
   ▼                           ▼
POST /invoices (8080)     SQLite (data/intake.db) + Review UI (8000)
```

## Project Structure

- `accounting_api.py` — Unmodified mock accounting system API from `TAKE_HOME.md`
- `run.py` / `start.sh` — Single-command launcher for API, Web UI, and `--cli` mode
- `src/invoice_intake/models.py` — Pydantic v2 schemas for extraction, verification, and audit logs
- `src/invoice_intake/extractor.py` — Google Gemini (`gemini-3.5-flash-lite`) multimodal extractor + token/cost tracker
- `src/invoice_intake/verifier.py` — Deterministic verification rules (Wareki dates, partner matching, tax/line math, duplicates, handwritten gates)
- `src/invoice_intake/pipeline.py` — End-to-end orchestrator + human approval/rejection handlers
- `src/invoice_intake/accounting_client.py` — HTTP client for the accounting API
- `src/invoice_intake/store.py` — SQLite persistence for records and audit trails
- `src/invoice_intake/app.py` & `static/index.html` — FastAPI server + side-by-side Human Review UI
- `tests/` — Unit tests for all 12 invoice edge cases + live `accounting_api.py` integration tests
- `SUBMISSION.md` — Completed assignment write-up
