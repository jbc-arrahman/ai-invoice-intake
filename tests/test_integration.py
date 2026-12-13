"""Live integration tests against accounting_api.py and FastAPI Review UI."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from invoice_intake.accounting_client import AccountingClient
from invoice_intake.app import create_app
from invoice_intake.models import ExtractedInvoice, ExtractedLine, HandwrittenNote, TokenUsage
from invoice_intake.pipeline import InvoicePipeline
from invoice_intake.store import InvoiceStore

ROOT_DIR = Path(__file__).resolve().parent.parent

# Ground-truth fixtures mirroring all 12 sample invoices
FIXTURES_BY_FILENAME: dict[str, ExtractedInvoice] = {
    "invoice_01.pdf": ExtractedInvoice(
        vendor_name="株式会社山田製作所",
        vendor_registration_no="T1010001000101",
        invoice_number="YM-2026-0107",
        issue_date_raw="2026年1月7日",
        issue_date="2026-01-07",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[
            ExtractedLine(description="精密部品A-100", quantity=120, unit="個", unit_price=1250, amount=150000, tax_code="T10"),
            ExtractedLine(description="精密部品B-220", quantity=40, unit="個", unit_price=3400, amount=136000, tax_code="T10"),
            ExtractedLine(description="梱包・輸送費", quantity=None, unit="式", unit_price=None, amount=18000, tax_code="T10"),
        ],
        subtotal=304000,
        tax_amount=30400,
        total_amount=334400,
    ),
    "invoice_02.pdf": ExtractedInvoice(
        vendor_name="大阪機械工業株式会社",
        vendor_registration_no="T4040004000404",
        invoice_number="OSK-26-0112",
        issue_date_raw="2026年1月12日",
        issue_date="2026-01-12",
        due_date_raw="2026年2月20日",
        due_date="2026-02-20",
        lines=[
            ExtractedLine(
                description=f"治具部材 No.{i:03d}",
                quantity=i + 5,
                unit="個",
                unit_price=800 + i * 130,
                amount=(i + 5) * (800 + i * 130),
                tax_code="T10",
            )
            for i in range(1, 27)
        ],
        subtotal=1419080,
        tax_amount=141908,
        total_amount=1560988,
    ),
    "invoice_03.pdf": ExtractedInvoice(
        vendor_name="東京フーズ株式会社",
        vendor_registration_no="T3030003000303",
        invoice_number="TF-2026-0115",
        issue_date_raw="2026年1月15日",
        issue_date="2026-01-15",
        due_date_raw="2026年2月15日",
        due_date="2026-02-15",
        lines=[
            ExtractedLine(description="業務用コーヒー豆 1kg", quantity=24, unit="袋", unit_price=2800, amount=67200, tax_rate_percent=8, tax_code="T08"),
            ExtractedLine(description="紙コップ 100個入", quantity=30, unit="箱", unit_price=1200, amount=36000, tax_rate_percent=10, tax_code="T10"),
            ExtractedLine(description="ミネラルウォーター 2L", quantity=48, unit="本", unit_price=180, amount=8640, tax_rate_percent=8, tax_code="T08"),
            ExtractedLine(description="配送手数料", quantity=None, unit="式", unit_price=None, amount=3500, tax_rate_percent=10, tax_code="T10"),
        ],
        subtotal=115340,
        tax_amount=10017,
        total_amount=125357,
    ),
    "invoice_04.jpg": ExtractedInvoice(
        vendor_name="有限会社佐藤商店",
        vendor_registration_no="T2020002000202",
        invoice_number="SATO-260118",
        issue_date_raw="2026/01/18",
        issue_date="2026-01-18",
        due_date_raw="2026/03/31",
        due_date="2026-03-31",
        lines=[
            ExtractedLine(description="事務用品セット", quantity=15, unit="セット", unit_price=4800, amount=72000, tax_code="T10"),
            ExtractedLine(description="コピー用紙 A4", quantity=60, unit="箱", unit_price=2450, amount=147000, tax_code="T10"),
        ],
        subtotal=219000,
        tax_amount=21900,
        total_amount=240900,
        handwritten_notes=[
            HandwrittenNote(text="受領 1/20 経理", location="header", severity="benign", affects_payment_or_amount=False)
        ],
    ),
    "invoice_05.jpg": ExtractedInvoice(
        vendor_name="みらいITソリューションズ株式会社",
        vendor_registration_no="T5050005000505",
        invoice_number="MIT-2026-011",
        issue_date_raw="2026年1月20日",
        issue_date="2026-01-20",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[
            ExtractedLine(description="基幹システム保守（1月分）", quantity=None, unit="式", unit_price=None, amount=280000, tax_code="T10"),
            ExtractedLine(description="障害対応（時間外）", quantity=6, unit="時間", unit_price=12000, amount=72000, tax_code="T10"),
            ExtractedLine(description="VPN 回線利用料", quantity=None, unit="式", unit_price=None, amount=45000, tax_code="T10"),
        ],
        subtotal=397000,
        tax_amount=39700,
        total_amount=436700,
    ),
    "invoice_06.jpg": ExtractedInvoice(
        vendor_name="ヤマダ製作所",
        vendor_registration_no="T1010001000101",
        invoice_number="YM-2026-0122",
        issue_date_raw="2026年1月22日",
        issue_date="2026-01-22",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[
            ExtractedLine(description="表面処理加工", quantity=200, unit="個", unit_price=340, amount=68000, tax_code="T10"),
            ExtractedLine(description="特急対応費", quantity=None, unit="式", unit_price=None, amount=25000, tax_code="T10"),
        ],
        subtotal=93000,
        tax_amount=9300,
        total_amount=102300,
    ),
    "invoice_07.jpg": ExtractedInvoice(
        vendor_name="株式会社山田製作所",
        vendor_registration_no="T1010001000101",
        invoice_number="YM-2026-0107",
        issue_date_raw="2026年1月7日",
        issue_date="2026-01-07",
        due_date_raw="2026年2月28日",
        due_date="2026-02-28",
        lines=[
            ExtractedLine(description="精密部品A-100", quantity=120, unit="個", unit_price=1250, amount=150000, tax_code="T10"),
            ExtractedLine(description="精密部品B-220", quantity=40, unit="個", unit_price=3400, amount=136000, tax_code="T10"),
            ExtractedLine(description="梱包・輸送費", quantity=None, unit="式", unit_price=None, amount=18000, tax_code="T10"),
        ],
        subtotal=304000,
        tax_amount=30400,
        total_amount=334400,
    ),
    "invoice_08.jpg": ExtractedInvoice(
        vendor_name="東京フーズ株式会社",
        vendor_registration_no="T3030003000303",
        invoice_number="TF-2026-0125",
        issue_date_raw="2026年1月25日",
        issue_date="2026-01-25",
        due_date_raw="2026年2月25日",
        due_date="2026-02-25",
        lines=[
            ExtractedLine(description="冷凍食材セット", quantity=12, unit="箱", unit_price=8600, amount=103200, tax_rate_percent=8, tax_code="T08"),
            ExtractedLine(description="保冷配送料", quantity=None, unit="式", unit_price=None, amount=6800, tax_rate_percent=10, tax_code="T10"),
        ],
        subtotal=110000,
        tax_amount=8936,
        total_amount=118936,
        handwritten_notes=[
            HandwrittenNote(text="至急", location="header", severity="warning", affects_payment_or_amount=False),
            HandwrittenNote(text="1234567 -> 5 に変更", location="bank_details", severity="critical", affects_payment_or_amount=True),
        ],
    ),
    "invoice_09.pdf": ExtractedInvoice(
        vendor_name="大阪機械工業株式会社",
        vendor_registration_no="T4040004000404",
        invoice_number="OSK-26-0128",
        issue_date_raw="2026年1月28日",
        issue_date="2026-01-28",
        due_date_raw="2026年2月20日",
        due_date="2026-02-20",
        lines=[
            ExtractedLine(description="シャフト加工", quantity=37, unit="個", unit_price=2733, amount=101121, tax_code="T10"),
            ExtractedLine(description="熱処理", quantity=37, unit="個", unit_price=891, amount=32967, tax_code="T10"),
        ],
        subtotal=134088,
        tax_amount=13408,
        total_amount=147497,
    ),
    "invoice_10.jpg": ExtractedInvoice(
        vendor_name="新星ロジスティクス株式会社",
        vendor_registration_no="T9090009000909",
        invoice_number="SSL-2026-0203",
        issue_date_raw="2026年2月3日",
        issue_date="2026-02-03",
        due_date_raw="2026年3月31日",
        due_date="2026-03-31",
        lines=[
            ExtractedLine(description="倉庫保管料（1月分）", quantity=None, unit="式", unit_price=None, amount=120000, tax_code="T10"),
            ExtractedLine(description="入出庫作業", quantity=340, unit="件", unit_price=220, amount=74800, tax_code="T10"),
        ],
        subtotal=194800,
        tax_amount=19480,
        total_amount=214280,
    ),
    "invoice_11.jpg": ExtractedInvoice(
        vendor_name="有限会社佐藤商店",
        vendor_registration_no="T2020002000202",
        invoice_number="SATO-260205",
        issue_date_raw="令和8年2月5日",
        issue_date="2026-02-05",
        due_date_raw="令和8年3月31日",
        due_date="2026-03-31",
        lines=[
            ExtractedLine(description="清掃用品一式", quantity=None, unit="式", unit_price=None, amount=34500, tax_code="T10"),
            ExtractedLine(description="トイレットペーパー", quantity=40, unit="箱", unit_price=1980, amount=79200, tax_code="T10"),
        ],
        subtotal=113700,
        tax_amount=11370,
        total_amount=125070,
    ),
    "invoice_12.jpg": ExtractedInvoice(
        vendor_name="みらいITソリューションズ株式会社",
        vendor_registration_no="T5050005000505",
        invoice_number="MIT-2026-014",
        issue_date_raw="2026年2月10日",
        issue_date="2026-02-10",
        due_date_raw="2026年3月31日",
        due_date="2026-03-31",
        lines=[
            ExtractedLine(description="業務システム改修", quantity=None, unit="式", unit_price=None, amount=450000, tax_code="T10"),
            ExtractedLine(description="追加ライセンス", quantity=5, unit="本", unit_price=24000, amount=120000, tax_code="T10"),
            ExtractedLine(description="値引き", quantity=None, unit="式", unit_price=None, amount=-30000, tax_code="T10"),
        ],
        subtotal=540000,
        tax_amount=54000,
        total_amount=594000,
    ),
}


class StubExtractor:
    """Deterministic stub returning ground-truth ExtractedInvoice fixtures."""

    def extract(self, file_path: str | Path, force: bool = False):
        name = Path(file_path).name
        return FIXTURES_BY_FILENAME[name], TokenUsage(
            model="gemini-3.5-flash-lite",
            prompt_tokens=1500,
            candidates_tokens=450,
            total_tokens=1950,
            estimated_cost_usd=0.001575,
            cached=True,
        )


@pytest.fixture(scope="module")
def live_accounting_api():
    proc = subprocess.Popen(
        [sys.executable, str(ROOT_DIR / "accounting_api.py")],
        cwd=str(ROOT_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 8.0
    while time.time() < deadline:
        try:
            if httpx.get("http://localhost:8080/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.15)
    else:
        proc.terminate()
        pytest.fail("accounting_api.py failed to start")

    yield "http://localhost:8080"
    proc.terminate()
    proc.wait(timeout=5)


def test_end_to_end_pipeline_and_review_ui(live_accounting_api: str, tmp_path: Path) -> None:
    client = AccountingClient(base_url=live_accounting_api)
    client.delete_all_invoices()

    store = InvoiceStore(db_path=tmp_path / "test.db")
    pipe = InvoicePipeline(extractor=StubExtractor(), client=client, store=store)
    app = create_app(pipeline=pipe, invoices_dir=ROOT_DIR / "invoices")
    http = TestClient(app)

    # 1. Process all 12 invoices
    res = http.post("/api/invoices/process-all")
    assert res.status_code == 200
    records = {r["id"]: r for r in res.json()["records"]}
    assert len(records) == 12

    # 8 auto-registered
    for inv_id in (
        "invoice_01",
        "invoice_02",
        "invoice_03",
        "invoice_04",
        "invoice_05",
        "invoice_06",
        "invoice_11",
        "invoice_12",
    ):
        assert records[inv_id]["status"] == "auto_registered", inv_id
        assert records[inv_id]["accounting_id"] is not None

    # 1 duplicate blocked
    assert records["invoice_07"]["status"] == "duplicate"

    # 3 held for human review
    assert records["invoice_08"]["status"] == "needs_review"
    assert records["invoice_09"]["status"] == "needs_review"
    assert records["invoice_10"]["status"] == "needs_review"

    # 2. Human approves invoice_08 after callback confirmation
    payload_08 = records["invoice_08"]["verification"]["normalized_payload"]
    approve_08 = http.post(
        "/api/invoices/invoice_08/approve",
        json={"payload": payload_08, "reviewer_note": "Confirmed bank change with Tokyo Foods"},
    )
    assert approve_08.status_code == 200
    assert approve_08.json()["status"] == "approved_registered"

    # 3. Human fixes 1-yen rounding on invoice_09 (147497 -> 147496) and approves
    payload_09 = dict(records["invoice_09"]["verification"]["normalized_payload"])
    payload_09["total_amount"] = 147496
    approve_09 = http.post(
        "/api/invoices/invoice_09/approve",
        json={"payload": payload_09, "reviewer_note": "Adjusted 1-yen total rounding"},
    )
    assert approve_09.status_code == 200
    assert approve_09.json()["status"] == "approved_registered"

    # 4. Summary & accounting API reflect 10 registered invoices
    summary = http.get("/api/summary").json()
    assert summary["accounting_api_ok"] is True
    assert summary["counts"]["auto_registered"] == 8
    assert summary["counts"]["approved_registered"] == 2
    assert summary["counts"]["needs_review"] == 1
    assert summary["counts"]["duplicate"] == 1
    assert len(client.list_invoices()) == 10

    # 5. UI HTML & file preview endpoint
    assert http.get("/").status_code == 200
    assert http.get("/api/invoices/invoice_01/file").status_code == 200
