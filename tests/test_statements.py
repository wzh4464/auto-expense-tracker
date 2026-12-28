"""Read real PDF bytes generated from fictional statement rows."""

import shutil
import warnings
from decimal import Decimal

import pytest

from src.core.pdf_processor import PDFProcessor
from tests.test_ocr import ticket

PERIOD = "Statement period: 12/15/2025 - 01/14/2026"
ROWS = [
    "Chase Credit Card",
    "Account ending in 1234",
    PERIOD,
    "12/31 COFFEE STORE 17.49",
    "01/01 BOOKS USD 1,292.88",
    "01/02 TAXI EUR 15.50 USD 16.15",
    "01/03 CAFE REFUND -2.00",
    "01/04 DINER 34.50 CR",
]


def make_pdf(path, pages):
    """Create searchable pages using a standard font without storing fixtures."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from PyPDF2 import PdfWriter
        from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject

    doc = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for rows in pages:
        doc.add_blank_page(width=720, height=900)
        page = doc.pages[-1]
        page[NameObject("/CropBox")] = page.mediabox
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        content = DecodedStreamObject()
        lines = " ".join(f"({line}) Tj T*" for line in rows)
        content.set_data(f"BT /F1 12 Tf 14 TL 20 865 Td {lines} ET".encode("ascii"))
        page[NameObject("/Contents")] = doc._add_object(content)
    with path.open("wb") as out:
        doc.write(out)


def test_chase_december_to_january_and_credits(tmp_path):
    path = tmp_path / "sample.pdf"
    make_pdf(path, [ROWS])
    data = PDFProcessor().read(path, currency="USD")
    assert data.bank == "Chase"
    assert data.account_last_four == "1234"
    assert data.period == ("2025-12-15", "2026-01-14")
    assert not data.review
    coffee, books, taxi, cafe, diner = data.transactions
    assert coffee.date == "2025-12-31" and books.date == "2026-01-01"
    assert coffee.merchant == "COFFEE STORE" and coffee.kind == "expense"
    assert coffee.amount == Decimal("17.49")
    assert books.amount == Decimal("1292.88")
    assert (taxi.currency, taxi.amount, taxi.merchant) == (
        "USD",
        Decimal("16.15"),
        "TAXI",
    )
    assert (taxi.foreign_currency, taxi.foreign_amount) == ("EUR", Decimal("15.50"))
    assert cafe.kind == diner.kind == "credit"
    assert cafe.amount == Decimal("2.00")


def test_amex_merchant_dates_and_citi_posting_dates():
    processor = PDFProcessor()
    amex = processor.parse("American Express\n04/09/26 BOOK SHOP $27.80")
    citi = processor.parse("Citi\n04/09/2026 04/10/2026 LUNCH USD 12.50")
    assert amex.bank == "Amex" and amex.transactions[0].date == "2026-04-09"
    assert citi.bank == "Citi" and citi.transactions[0].date == "2026-04-09"
    assert citi.transactions[0].merchant == "LUNCH"
    assert citi.transactions[0].amount == Decimal("12.50")


def test_explicit_refund_cannot_be_presented_as_a_purchase():
    result = PDFProcessor().parse("Chase\n12/01/2026 REFUND BAKERY $7.12")
    assert result.transactions[0].kind == "credit"


def test_wrong_total_column_cannot_be_accepted_as_one_charge():
    result = PDFProcessor().parse("Chase\n2026-01-02 COFFEE 10.99 421.88")
    assert result.review and not result.transactions


def test_starred_payments_and_interest_have_different_kinds_from_purchases():
    sample = (
        "American Express\n12/11/25* ONLINE PAYMENT -$123.00\n"
        "12/11/25 STORE $80.70\n12/12/25 Interest Charge on Purchases $9.75"
    )
    result = PDFProcessor().parse(sample)
    assert [(t.kind, t.amount) for t in result.transactions] == [
        ("credit", Decimal("123.00")),
        ("expense", Decimal("80.70")),
        ("interest", Decimal("9.75")),
    ]


def test_duplicate_reference_and_ambiguous_same_day_purchases(tmp_path):
    path = tmp_path / "overlap.pdf"
    one = "2026-01-02 CAFE REF#AB11 10.00"
    two = "2026-01-02 CAFE REF#AB12 10.00"
    cash = "2026-01-02 BOOKS 2.00"
    make_pdf(path, [["Citi", one, cash], [one, two, cash]])
    result = PDFProcessor().read(path)
    assert [r.reference for r in result.transactions] == ["AB11", None, "AB12", None]
    assert len(result.review) == 2
    assert result.transactions[-1].confidence < 0.8
    assert result.transactions[-1].possible_duplicate


def test_ambiguous_or_impossible_dates_cannot_be_imported():
    processor = PDFProcessor()
    for bad in [
        "12/31 SOMEWHERE 19.80",
        "2026-02-30 FOOD 24.00",
        "2026-10-02 UNKNOWN AMOUNT",
        "2026-10-03 STORE 5..40",
        "2026-10-04 SHOP 0.00",
    ]:
        result = processor.parse(bad)
        assert result.review and not result.transactions
    assert processor.parse("No dated rows").review
    assert not processor.parse(PERIOD + "\n06/20 SHOP 4.00").transactions


def test_bad_page_does_not_destroy_other_pages(tmp_path):
    path = tmp_path / "mixed.pdf"
    make_pdf(path, [ROWS, ["We do not recognize this layout"], ["01/13 TAXI 8.00"]])
    result = PDFProcessor().read(path)
    assert len(result.transactions) == 6
    assert result.transactions[-1].page == 3
    assert result.review and "2" in result.review[0]
    path.write_bytes(b"bad PDF")
    with pytest.raises(ValueError, match="PDF"):
        PDFProcessor().read(path)


@pytest.mark.skipif(not shutil.which("tesseract"), reason="local OCR not installed")
def test_scanned_page_marks_ocr_for_review(tmp_path):
    path = tmp_path / "scan.pdf"
    ticket(["CITI", "2026-01-02 CAFE 19.90"]).save(path, "PDF", resolution=144)
    data = PDFProcessor().read(path)
    assert len(data.transactions) == 1
    row = data.transactions[0]
    assert row.amount == Decimal("19.90") and row.merchant == "CAFE"
    assert row.source == "ocr" and row.confidence < 0.8 and data.review


def test_multi_page_volume_and_malformed_row(tmp_path):
    path = tmp_path / "big.pdf"
    pages = [
        [f"2026-12-18 SHOP {batch}-{i} USD {i+1}.25" for i in range(40)]
        for batch in range(3)
    ]
    pages[0].append("2026-12-18 CAFE ???")
    make_pdf(path, pages)
    result = PDFProcessor().read(path)
    assert len(result.transactions) == 120
    assert result.review
    assert sum(t.amount for t in result.transactions) == Decimal("2490.00")
