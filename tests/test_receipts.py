"""Receipts must stay reviewable even if key facts are absent."""

import json
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from src.core.ai_extractor import extract_receipt, local_model

CAFE = """Example Cafe
2026-12-18 08:15
SUBTOTAL 20.00
TAX 1.20
TIP 2.00
TOTAL HKD 23.20
CASH 50.00
CHANGE 26.80"""


def test_total_not_change_or_subtotal():
    result = extract_receipt(CAFE, default_currency="USD")
    assert result.amount == Decimal("23.20")
    assert result.currency == "HKD"
    assert result.merchant == "Example Cafe"
    assert result.date == "2026-12-18" and result.time == "08:15"
    assert result.tax == Decimal("1.20") and result.tip == Decimal("2.00")
    assert 0 < result.confidence["amount"] <= 1
    assert result.confidence["merchant"] <= result.confidence["amount"]


@pytest.mark.parametrize(
    "store,printed,amount,code",
    [
        ("海港店", "合計：HK$1,234.50", "1234.50", "HKD"),
        ("早餐店", "实付 ￥18.00", "18.00", "CNY"),
        ("Bistro", "TOTAL € 34,50", "34.50", "EUR"),
        ("Fuel Stop", "AMOUNT DUE: US$ 89.00", "89", "USD"),
        ("Central", "Grand Total 120.70 GBP", "120.70", "GBP"),
        ("Corner Shop", "Total 1.20", "1.20", "USD"),
        ("車站", "總計 TWD 90", "90", "TWD"),
    ],
)
def test_currency_and_localized_totals(store, printed, amount, code):
    result = extract_receipt(f"{store}\n2026/12/08\n{printed}", default_currency="USD")
    assert result.merchant == store
    assert (result.currency, result.amount) == (code, Decimal(amount))
    assert result.date == "2026-12-08"


@pytest.mark.parametrize(
    "text",
    [
        "Subtotal 9.12\nCash 50",
        "PAYMENT\nTOTAL 23.00\nTOTAL 24.00",
        "foo\nTOTAL -7.70",
        "TOTAL 0.00",
        "SHOP\nTOTAL 1,2,3",
        "SHOP\nTOTAL 10.999 USD",
        "",
    ],
)
def test_no_invented_total(text):
    result = extract_receipt(text)
    assert result.amount is None
    assert result.warnings and result.confidence["amount"] == 0
    assert result.date is None


def test_no_silent_locale_or_date_guessing():
    record = extract_receipt("02/03/2026\nTOTAL $50.00")
    assert record.date is None and record.merchant is None
    assert record.currency is None and record.warnings
    record = extract_receipt("2026-02-30\nTOTAL 29.00")
    assert record.date is None


def test_conflicting_currencies_are_flagged_and_a_dollar_sign_can_have_a_suffix():
    assert extract_receipt("Cafe\nTOTAL $19.90 HKD").currency == "HKD"
    conflict = extract_receipt("Cafe\nTOTAL USD 8.20 EUR")
    assert conflict.amount is None and conflict.warnings


def test_ambiguous_yen_symbol_does_not_override_account_currency():
    assert extract_receipt("Cafe\nTOTAL ¥900", default_currency="JPY").currency == "JPY"


@pytest.mark.parametrize(
    "printed",
    [
        "TOTAL SALES (INCLUSIVE OF GST) : RM 18.20",
        "Total incl. GST@6% RM18.20",
        "TOTAL AMT. PAYABLE (MYR): 18.20",
        "Total (RM) : 18.20",
        "Total:\nRM 18.20",
        "Total Amount: RM18.20\nNett Total: RM18.20",
        "TOTAL RM 18.19\nROUNDING ADJUSTMENT 0.01\nTOTAL ROUNDED RM 18.20",
        "TOTAL : 18.20\nNET TOTAL (MYR) : 18.20",
        "TOTAL AMT .......... RM 18.20",
        "TOTAL PAYABLE: RM 18. 20",
        "TOTAL (RM) : 18 . 20",
    ],
)
def test_inclusive_payable_and_rounded_totals(printed):
    result = extract_receipt("Cafe\nTOTAL TAX 1.20\n" + printed + "\nCASH 50.00")
    assert result.amount == Decimal("18.20") and result.currency == "MYR"


@pytest.mark.parametrize(
    "text",
    [
        "AMT DUE RM 31.50",
        "NET AMT: RM 31.50",
        "TOTAL RM INCL. OF GST 31.50",
        "TOTAL WITH GST @ 6% RM 31.50",
        "11:32:17 TOTAL: RM 31.50",
        "TOTAL 31.52\nROUNDING ADJ -0.02\nTOTAL: RM 31.50",
        "ROUNDING (RM) : -0.02\nTOTAL (RM) : 31.50",
        "ROUNDING 0.01\nNET TOTAL RM 31.50",
        "TOTAL ROUNDED (RM) 31.50\nCASH 32.00",
    ],
)
def test_final_amount_labels_with_currency_and_rounding(text):
    result = extract_receipt("Example Store\n" + text)
    assert (result.amount, result.currency) == (Decimal("31.50"), "MYR")


@pytest.mark.parametrize(
    "line",
    [
        "TOTAL TAX 12.20",
        "TOTAL GST 12.20",
        "TOTAL QTY 4",
        "TOTAL ITEMS 2",
        "TOTAL SAVINGS RM 1.22",
        "TOTAL EXCLUDING TAX: USD 12.00",
        "TOTAL:\nCASH 99.00",
        "TOTAL ROUNDED USD 1.20\nTOTAL ROUNDED HKD 1.20",
        "TOTAL DUE 4.12\nAMOUNT DUE 5.33",
        "TOTAL 16.50\nROUNDING ADJ +0.01\nTOTAL 99.20",
        "TOTAL 78.30\nROUNDING 0.00\nTOTAL ROUNDED 89.50",
        "TOTAL 81.01\nTOTAL ROUNDED 9.16",
        "TOTAL (RM) HKD 31.50",
        "TOTAL 5.00\nROUNDING ADJ -0.01",
        "TOTAL PAYABLE: -5.00",
        "TOTAL PAYABLE: 9.99 16.00",
        "TOTAL RM 4.02\nROUNDING -0.02\nTOTAL 4.01",
        "ROUNDING 2.00\nTOTAL 4.01",
    ],
)
def test_nonpayable_and_conflicting_labels_are_not_amounts(line):
    assert extract_receipt("Shop\n" + line).amount is None


@pytest.mark.parametrize(
    "header,expected",
    [
        ("TAX INVOICE\nExample Books SDN. BHD. (123456-A)", "Example Books SDN. BHD."),
        ("Example\nNorth Food Trading", "North Food Trading"),
        ("Blue Moon\nCO. (M) SDN BHD\n(321456-A)", "Blue Moon CO. (M) SDN BHD"),
        ("Sun &\nSky", "Sun & Sky"),
        ("Example Retail (220045-T)", "Example Retail"),
        ("Example Retail SDN BHD (220045 T)", "Example Retail SDN BHD"),
        ("Example (Central)", "Example (Central)"),
        ("Receipt\n7 Hills Cafe", "7 Hills Cafe"),
        ("Invoice 1234\n2026-09-20", None),
    ],
)
def test_store_headers_and_registration_numbers(header, expected):
    assert extract_receipt(header + "\nTOTAL 7.00").merchant == expected


def test_model_cannot_change_a_printed_total_or_supply_invalid_output():
    def bad_total(_):
        return '{"amount":"1.00","currency":"EUR","merchant":"Invented Store"}'

    record = extract_receipt(CAFE, model=bad_total)
    assert record.amount == Decimal("23.20")
    assert record.currency == "HKD"
    assert record.merchant == "Example Cafe"
    assert record.warnings
    for reply in ["not JSON", '{"amount":-1}', '{"amount":12,"launch":true}']:
        partial = extract_receipt("Faint ink", model=lambda _, data=reply: data)
        assert partial.amount is None
        assert partial.warnings


def test_local_model_suggestions_are_low_confidence_and_need_confirmation():
    record = extract_receipt(
        "Example Cafe\nPaid 16.50",
        model=lambda _: '{"amount":"16.50","currency":"HKD","items":["Tea"]}',
    )
    assert record.amount == Decimal("16.50")
    assert record.items == ["Tea"]
    assert record.confidence["amount"] <= 0.5
    assert record.warnings


def test_ollama_contract_with_a_loopback_only_fixture():
    class Reply(BaseHTTPRequestHandler):
        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            ok = (
                self.path == "/api/chat"
                and req["model"] == "local-demo"
                and not req["stream"]
                and req["format"]["type"] == "object"
                and req["messages"][-1]["content"] == "Synthetic Receipt"
            )
            self.send_response(200 if ok else 400)
            self.end_headers()
            self.wfile.write(b'{"message":{"content":"{\\"amount\\":10}"}}')

    with HTTPServer(("127.0.0.1", 0), Reply) as server:
        runner = Thread(target=server.handle_request, daemon=True)
        server.timeout = 3
        runner.start()
        evaluate = local_model("local-demo", port=server.server_port)
        result = extract_receipt("Synthetic Receipt", model=evaluate)
        runner.join(4)
        assert result.amount == Decimal(10)


def test_unavailable_model_preserves_printed_data():
    def offline(_):
        raise ConnectionRefusedError()

    result = extract_receipt(CAFE, model=offline)
    assert result.amount == Decimal("23.20")
    assert result.warnings
