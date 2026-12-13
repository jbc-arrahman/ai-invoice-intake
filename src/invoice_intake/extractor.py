"""Multimodal invoice extraction using Google Gemini (gemini-3.5-flash-lite)."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
from pathlib import Path
from typing import Tuple

from google import genai
from google.genai import types

from invoice_intake.models import ExtractedInvoice, TokenUsage

# Gemini 3.5 Flash-Lite pricing estimate (USD per 1M tokens)
INPUT_USD_PER_1M = 0.30
OUTPUT_USD_PER_1M = 2.50

EXTRACTION_PROMPT = """You are an expert Japanese accounting document reader.
Extract all structured fields from this Japanese invoice (PDF or scanned image) into the required JSON schema.

CRITICAL RULES:
1. Read ALL pages and ALL line items completely. Do not skip or summarize lines.
2. Extract numbers LITERALLY as printed on the invoice:
   - Do NOT recalculate or silently "fix" subtotal, tax_amount, or total_amount even if they look slightly off.
   - All amounts must be integers in JPY (strip ¥, 円, commas).
   - Convert Japanese discount markers such as △, ▲, or - into negative integers (e.g. "△ 30,000" -> -30000).
   - If quantity or unit_price is blank (for example on a lump-sum 式 line), set it to null.
   - If unit is blank, use "式".
3. Tax rates:
   - Map 10% lines to tax_code "T10" and tax_rate_percent 10.
   - Map 8% reduced-rate lines (軽減税率 / 8%) to tax_code "T08" and tax_rate_percent 8.
   - If no per-line tax rate is printed, infer from the invoice's tax breakdown section (e.g. 消費税 10% -> T10).
4. Dates:
   - Preserve issue_date_raw and due_date_raw literally as printed.
   - Convert issue_date and due_date to YYYY-MM-DD.
   - For Japanese era (Wareki) dates: 令和N年 = 2018 + N (e.g. 令和8年2月5日 -> 2026-02-05).
5. Handwritten notes, stamps, and manual edits (VERY IMPORTANT):
   - Inspect the entire page carefully for handwritten text, red/blue pen edits, strikethroughs, or stamps.
   - Routine internal office receipt stamps (e.g. "受領 1/20 経理") -> severity="benign", affects_payment_or_amount=false.
   - Urgent/informational stamps or notes (e.g. "至急") -> severity="warning", affects_payment_or_amount=false.
   - ANY handwritten change, strikethrough, or addition affecting bank transfer details (口座番号 / お振込先), amounts, due dates, or vendor name -> severity="critical", affects_payment_or_amount=true.
6. Confidence:
   - Set confidence to "high" only if all text, numbers, and handwritten marks are clearly legible.
   - Set "medium" or "low" if scan quality is blurry, clipped, or ambiguous, and explain in extraction_notes.
"""


def compute_file_hash(file_path: Path) -> str:
    """Return SHA-256 hex digest of a file."""
    return hashlib.sha256(file_path.read_bytes()).hexdigest()


def detect_mime_type(file_path: Path) -> str:
    """Detect MIME type for supported invoice files."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return "application/pdf"
    if suffix in (".jpg", ".jpeg"):
        return "image/jpeg"
    if suffix == ".png":
        return "image/png"
    guessed, _ = mimetypes.guess_type(str(file_path))
    return guessed or "application/octet-stream"


def estimate_cost_usd(prompt_tokens: int, candidates_tokens: int) -> float:
    """Estimate USD cost for a Gemini 3.5 Flash-Lite call."""
    return round(
        (prompt_tokens / 1_000_000) * INPUT_USD_PER_1M
        + (candidates_tokens / 1_000_000) * OUTPUT_USD_PER_1M,
        6,
    )


class GeminiInvoiceExtractor:
    """Extracts structured Japanese invoice data using Gemini Vision."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        cache_dir: str | Path = "data/cache",
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, file_hash: str) -> Path:
        safe_model = self.model.replace("/", "_")
        return self.cache_dir / f"{file_hash}_{safe_model}.json"

    def extract(
        self, file_path: str | Path, force: bool = False
    ) -> Tuple[ExtractedInvoice, TokenUsage]:
        """Extract an invoice, returning (ExtractedInvoice, TokenUsage)."""
        path = Path(file_path)
        file_bytes = path.read_bytes()
        file_hash = hashlib.sha256(file_bytes).hexdigest()
        cache_file = self._cache_path(file_hash)

        if not force and cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            extracted = ExtractedInvoice.model_validate(cached["extracted"])
            usage = TokenUsage.model_validate(cached["usage"])
            usage.cached = True
            return extracted, usage

        if not self.api_key or self.api_key == "your-gemini-api-key-here":
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in your .env file or environment."
            )

        client = genai.Client(api_key=self.api_key)
        mime_type = detect_mime_type(path)

        response = client.models.generate_content(
            model=self.model,
            contents=[
                types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                EXTRACTION_PROMPT,
            ],
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=ExtractedInvoice,
            ),
        )

        if response.parsed is not None and isinstance(response.parsed, ExtractedInvoice):
            extracted = response.parsed
        else:
            extracted = ExtractedInvoice.model_validate_json(response.text)

        meta = response.usage_metadata
        prompt_tokens = int(getattr(meta, "prompt_token_count", 0) or 0)
        candidates_tokens = int(getattr(meta, "candidates_token_count", 0) or 0)
        total_tokens = int(getattr(meta, "total_token_count", prompt_tokens + candidates_tokens) or 0)

        usage = TokenUsage(
            model=self.model,
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=estimate_cost_usd(prompt_tokens, candidates_tokens),
            cached=False,
        )

        cache_file.write_text(
            json.dumps(
                {
                    "extracted": extracted.model_dump(),
                    "usage": usage.model_dump(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return extracted, usage
