# Submission

- Name: Salman Ar Rahman
- Submission date (YYYY-MM-DD): 2026-12-14
- Hours actually spent: ~7 hours
- Repository / how to run it: https://github.com/jbc-arrahman/ai-invoice-intake — Run `./start.sh` to launch the accounting API on `:8080` and the Review UI on `:8000`. Use `.venv/bin/python run.py --cli` for headless mode, or `.venv/bin/pytest -v` to run the test suite. Demo video: `Screen Recording 2026-12-14 at 12.19.14 AM.mov` (in project root).

## 1. Understanding the request

In the email, the CEO described a familiar month-end bottleneck: staff are re-typing supplier invoices into the accounting system one by one, leading to overtime and a near-miss duplicate payment. On the surface, the request sounds like "use AI to read invoices and enter them automatically."

When I inspected the 12 sample invoices, it became clear that blind 100% automation would actually make things *worse* for an accounting team. The samples include a duplicate invoice, a 1-yen arithmetic mismatch, an unregistered supplier, and a red-pen handwritten change to a bank account number.

So the problem I actually set out to solve is **safe, auditable invoice intake**:

- Automatically process and register clean, unambiguous invoices end to end (8 of the 12 samples).
- Deterministically catch and hold anything risky, inconsistent, or unrecognized for a human to review before money moves or bad data enters the ledger (the remaining 4 samples).

## 2. What you would have asked the client

Since I could not follow up directly, I documented the key ambiguities I noticed in the samples and made conservative, accounting-safe assumptions for each:

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| If a supplier's printed total differs from the accounting system's per-tax-code floor calculation by 1 yen (as in `invoice_09.pdf`: `147,497` printed vs. `147,496` calculated), should we auto-adjust it or stop it? | Hold the invoice in `needs_review` and never silently change the total. | Silently editing invoice totals breaks auditability against the original PDF and can hide genuine billing mistakes. |
| How should handwritten edits to bank transfer details (`お振込先`, as in `invoice_08.jpg`) be handled? | Treat any handwritten edit affecting bank details, amounts, or dates as **critical** and require human review before registration. | Unverified bank account changes on an invoice are a classic payment-fraud risk. The accounting API does not store bank details either, so ignoring the note would erase that signal completely. |
| What about routine internal office stamps such as `受領 1/20 経理` (`invoice_04.jpg`)? | Log routine receipt stamps as benign and allow auto-registration to continue. | Blocking every stamped scan would defeat the purpose of automation for normal paper workflows. |
| What should happen when an invoice arrives from a supplier not in the partner master (`invoice_10.jpg`)? | Hold it in `needs_review` with `PARTNER_NOT_FOUND` rather than auto-creating a vendor. | Adding a new vendor to the accounting master should go through finance approval and tax/bank verification. |
| How should negative discount lines (`値引き △ 30,000` in `invoice_12.jpg`) be sent to the API? | Convert `△` / `▲` markers into negative integers (`-30000`) on `lines[].amount`. | This preserves the line-item breakdown accurately and ensures the line sum matches the printed subtotal (`540,000`). |
| Should we expect Japanese era (Wareki) dates like `令和8年2月5日` (`invoice_11.jpg`)? | Parse `令和`, `平成`, and `昭和` dates in Python (`令和N年 = 2018 + N`) and cross-check the LLM's output. | The accounting API strictly rejects anything outside `YYYY-MM-DD`. |

## 3. Scoping decisions

### What you built

- **Multimodal extractor (`extractor.py`)** using `gemini-3.5-flash-lite` with strict Pydantic structured output (`temperature=0.0`) and local SHA-256 caching so re-runs do not burn extra API calls.
- **Deterministic verifier (`verifier.py`)** that checks Wareki/kanji dates, matches suppliers against `GET /partners` (`registration_no` → official `name` → `aliases`), recalculates line sums and floor-rounded consumption tax (`T10` / `T08`), detects duplicates, and blocks critical handwritten edits.
- **Accounting API client and pipeline (`accounting_client.py`, `pipeline.py`)** with clean handling for `409 DUPLICATE_INVOICE`, `422 AMOUNT_MISMATCH`, and `400 PARTNER_NOT_FOUND`.
- **Human-in-the-loop Review Console (`app.py`, `static/index.html`)** where staff can view the original PDF/image side by side with the extracted fields, inspect which checks passed or failed, edit line items or totals, and approve or reject with an audit note saved in SQLite.
- **One-command launcher (`start.sh` / `run.py`)** plus **15 automated unit and live integration tests** (`tests/`).

### What you left out, and why

- **Email / shared-folder watcher daemon:** I replaced automatic IMAP or Drive polling with batch directory processing and file upload in the UI. It keeps the demo self-contained within 8 hours while proving the same intake pipeline.
- **Automated vendor onboarding:** Out of scope because creating a new supplier record in the accounting master belongs in a separate finance approval workflow.
- **User accounts, SSO, and RBAC for the Review UI:** I built a single-operator local console with reviewer notes in the audit trail. In production, auth and role-based approval limits would sit in front of this app.

## 4. Design and technology choices

```text
PDF / JPG Scan (invoices/)
        │
        ▼
Gemini 3.5 Flash-Lite (extractor.py)  ──► SHA-256 cache (data/cache/)
  • Native PDF & image vision
  • Strict JSON schema (temperature=0.0)
  • Literal numbers + handwritten note classification
        │
        ▼
Deterministic Verifier (verifier.py)
  • Wareki / kanji / slash date parsing + ordering check
  • Partner matching: registration_no → name → aliases
  • Line math + per-tax-code floor rounding (T10 / T08)
  • Duplicate check against GET /invoices
  • Handwritten payment-edit & confidence gate
        │
   ┌────┴─────────────────────────┐
   ▼                              ▼
Clean invoice                Flagged / duplicate
   │                              │
   ▼                              ▼
POST /invoices (:8080)       SQLite (data/intake.db)
                             + Review UI (:8000)
```

I chose **`gemini-3.5-flash-lite`** because it handles multi-page PDFs, scanned-only PDFs, and JPG images directly in a single call—no separate PDF-to-image conversion or OCR glue code required. It also handles Japanese layouts and handwritten notes well, supports strict JSON schema output, has a free tier, and costs only about $0.0016 per invoice. (Earlier development targeted `gemini-2.5-flash`, which has since been deprecated for new users in favor of `gemini-3.5-flash-lite`.)

**What I decided against:**

- **Traditional OCR (e.g., Tesseract) + regex rules:** Too fragile across different supplier layouts, weak on dense tables and red-pen edits, and requires extra preprocessing to rasterize PDFs.
- **Small local vision models (such as `moondream`):** Not reliable enough on dense 26-line Japanese tables (`invoice_02.pdf`) or small handwritten bank-account edits (`invoice_08.jpg`).

## 5. How you used AI, and how you checked it

### What you delegated to AI

I used the LLM only for what it is genuinely good at: reading messy, varied Japanese document layouts (text PDFs, multi-page PDFs, scanned PDFs, and photos/scans) into a typed JSON schema, and transcribing/flagging handwritten notes and office stamps. I also used AI coding assistance during development for boilerplate and test scaffolding.

### How you verified the output

I treated the LLM's output as **untrusted input** and checked every critical field in plain Python before touching the accounting API:

- **Arithmetic:** The prompt tells the model to extract printed numbers *literally* without trying to fix them. Then `verifier.py` recomputes `quantity * unit_price`, sums all line items, calculates `math.floor(subtotal * rate)` per tax code, and compares against the printed subtotal, tax, and total.
- **Dates:** `parse_japanese_date()` independently parses the raw printed date strings (including `令和` era dates) and flags any mismatch against the model's `YYYY-MM-DD` conversion.
- **Suppliers:** The model never chooses a `partner_code`. `match_partner()` resolves it strictly from `GET /partners` (tax registration number first, then normalized official name, then aliases).
- **Handwritten notes:** Any note flagged as affecting bank details, amounts, or dates is hard-blocked for human review.

### A case where the AI got it wrong

When unguided, vision models often try to be "helpful" and silently fix a 1-yen discrepancy like `invoice_09.pdf` (`134,088 + 13,408 = 147,496` vs. the printed `147,497`), or downplay a handwritten red-pen bank change like `invoice_08.jpg`. Explicitly instructing literal extraction and backing it up with deterministic math and risk gates in Python prevents both mistakes.

In the live `gemini-3.5-flash-lite` run on `invoice_08.jpg`, the model correctly flagged the red-pen handwritten bank-account modification as `critical`, but transcribed the digits slightly truncated (`34567 5 に変更` instead of the full account number). That is exactly why the pipeline never trusts raw OCR for payment changes and routes the invoice to side-by-side human review against the original scan.

## 6. Integrating with the accounting system

| Invoice | Result | How you handled it |
|---|---|---|
| `invoice_01.pdf` | Registered automatically | Matched `P-1001` (`株式会社山田製作所`); 3 lines including a lump-sum `式` line (`null` qty/price); posted `334,400` JPY (`201`). |
| `invoice_02.pdf` | Registered automatically | 2-page PDF with 26 lines; extracted both pages, matched `P-1004`, and posted `1,560,988` JPY (`201`). |
| `invoice_03.pdf` | Registered automatically | Mixed `T08` (`75,840` → `6,067` floor tax) and `T10` (`39,500` → `3,950` tax); posted `125,357` JPY (`201`). |
| `invoice_04.jpg` | Registered automatically | Normalized slash dates (`2026/01/18`); logged benign receipt stamp `受領 1/20 経理` without blocking; posted `240,900` JPY (`201`). |
| `invoice_05.jpg` | Registered automatically | Handled multiple `式` lines with `null` qty/price; matched `P-1005`; posted `436,700` JPY (`201`). |
| `invoice_06.jpg` | Registered automatically | Matched alias `ヤマダ製作所` + `T1010001000101` to `P-1001`; posted `102,300` JPY (`201`). |
| `invoice_07.jpg` | Blocked as duplicate | Caught `(P-1001, YM-2026-0107)` already registered from `invoice_01.pdf` before posting (`409 DUPLICATE_INVOICE` also handled). |
| `invoice_08.jpg` | Held for review | Blocked due to a critical red-pen bank change (`1234567 -> 5 に変更`); waits for human/vendor callback approval in the Review UI. |
| `invoice_09.pdf` | Held for review | Scanned PDF; verifier caught a 1-yen `AMOUNT_MISMATCH` (`147,497` printed vs. `147,496` calculated). |
| `invoice_10.jpg` | Held for review | `新星ロジスティクス株式会社` (`T9090009000909`) is missing from `GET /partners`; blocked with `PARTNER_NOT_FOUND` until onboarded. |
| `invoice_11.jpg` | Registered automatically | Converted Wareki dates (`令和8年2月5日` → `2026-02-05`, `令和8年3月31日` → `2026-03-31`); posted `125,070` JPY (`201`). |
| `invoice_12.jpg` | Registered automatically | Converted discount line `値引き △ 30,000` to `-30000`; subtotal `540,000` + tax `54,000` = `594,000` JPY posted (`201`). |

## 7. Cost, limits, and risk in production

- **Cost per invoice:** Roughly **$0.0016 USD** (~¥0.24 JPY) on `gemini-3.5-flash-lite` (assuming ~1,500 input tokens at $0.30/1M and ~450 output tokens at $2.50/1M).
- **Monthly cost at 1,000 invoices per month:** Roughly **$1.60 USD/month** (~¥240 JPY/month) in LLM costs, plus $10–$20/month for a small container to host the app and database.
- **Processing time per invoice:** About **2–5 seconds** end to end (observed **36 seconds total** for the 12-invoice live batch, or **~3 seconds/invoice** on average). Almost all of that is Gemini vision latency; the deterministic checks and accounting API call take under 50 ms.
- **Where this breaks first:**
  1. **Very long invoices (50+ line items):** Risk of hitting output limits or timing out; can be mitigated with per-page chunking and background workers.
  2. **Month-end traffic spikes:** Sequential processing can hit API rate limits (`429`); an async queue with exponential backoff and retry handling would solve this.
  3. **Concurrent duplicate submissions:** Two identical files processed at the exact same moment need a database-level unique constraint on `(partner_code, invoice_number)` in addition to the accounting API's `409` check.
- **How you would find out if something was registered incorrectly:** Every registered `accounting_id` is tied in `data/intake.db` to its source file hash, raw LLM output, verification checks, and reviewer note. In production, I would add a daily reconciliation job comparing `GET /invoices` against the intake log, plus a weekly random spot-check of 5–10% of auto-registered invoices by finance staff.

## 8. What you would do with another 8 hours

1. **Automated inbox ingestion and background queue:** Watch an email inbox or cloud storage folder, deduplicate uploads by SHA-256 hash, and process batches asynchronously with rate-limit backoff and retries.
2. **Daily reconciliation and alerting dashboard:** Compare registered records in the accounting API against the intake audit DB and alert staff on any drift, failed retries, or aging `needs_review` items.
3. **Production authentication and approval thresholds:** Add SSO/RBAC and enforce dual approval for high-value invoices (for example, over ¥1,000,000) or any invoice with modified bank details.
