"""Statement review without importing any transactions."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Literal, Optional, Set, Tuple

import pdfplumber
from pdfminer.pdfdocument import PDFException
from pdfplumber.utils.exceptions import PdfminerException

from .ocr_processor import OCR_ERRORS, OCRProcessor

_DAY = r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)"
_FIRST = re.compile(rf"^({_DAY})\*?\s+(?:{_DAY}\s+)?(.+)$")
_PERIOD = re.compile(rf"({_DAY})\s+(?:-|to|–)\s+({_DAY})", re.I)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}"
_CURRENCY = r"USD|HKD|CNY|TWD|EUR|GBP|JPY|CAD|AUD|SGD|CHF"
_ROW = re.compile(
    rf"(?P<merchant>.+?)"
    rf"(?:\s+(?:AUTH|REF)#(?P<reference>[\w-]+))?"
    rf"(?:\s+(?P<fx>{_CURRENCY})\s+(?P<original>{_AMOUNT}))?"
    rf"(?:\s+(?P<code>{_CURRENCY}))?"
    rf"\s+(?P<sign>-|\()?\$?(?P<value>{_AMOUNT})(?P<end>\)|\s+CR)?$",
    re.I,
)
Period = Tuple[str, str]
Page = Tuple[str, str]


def _resolve(value: str, period: Optional[Period] = None) -> str:
    if "-" in value:
        return date.fromisoformat(value).isoformat()
    if value.count("/") == 2:
        fmt = "%m/%d/%Y" if len(value.split("/")[-1]) == 4 else "%m/%d/%y"
        return datetime.strptime(value, fmt).date().isoformat()
    if not period:
        raise ValueError("No year or billing period")
    month, day = (int(n) for n in value.split("/"))
    choices = set()
    for year in {int(x[:4]) for x in period}:
        try:
            when = date(year, month, day).isoformat()
        except ValueError:
            continue
        if period[0] <= when <= period[1]:
            choices.add(when)
    if len(choices) != 1:
        raise ValueError("Date outside the billing period or ambiguous")
    return choices.pop()


@dataclass
class Transaction:  # pylint: disable=too-many-instance-attributes
    """One bill line. A credit is not automatically income."""

    date: str
    merchant: str
    amount: Decimal
    currency: str
    kind: Literal["expense", "credit", "interest"]
    page: int
    source: str
    confidence: float
    reference: Optional[str] = None
    foreign_currency: Optional[str] = None
    foreign_amount: Optional[Decimal] = None
    possible_duplicate: bool = False


def _parse_row(
    line: str, statement: "Statement", currency: str, page: int, source: str
) -> Transaction:
    first = _FIRST.fullmatch(line)
    match = _ROW.fullmatch(first[2]) if first else None
    if not first or not match or (match["sign"] == "(") != (match["end"] == ")"):
        raise ValueError("Ambiguous transaction")
    amount = Decimal(match["value"].replace(",", ""))
    if amount <= 0 or amount >= 10**14:
        raise ValueError("Invalid amount")
    merchant = match["merchant"].strip()
    if re.search(rf"(?:^|\s)\$?{_AMOUNT}$", merchant):
        raise ValueError("Multiple possible charge columns")
    credit = (
        match["sign"]
        or match["end"]
        or re.search(r"\b(?:REFUND|REVERSAL|PAYMENT RECEIVED)\b", merchant, re.I)
    )
    interest = re.match(r"^interest (?:charge|charged)\b", merchant, re.I)
    return Transaction(
        date=_resolve(first[1], statement.period),
        merchant=merchant,
        amount=amount,
        currency=(match["code"] or currency).upper(),
        kind="credit" if credit else "interest" if interest else "expense",
        page=page,
        source=source,
        confidence=0.7 if source == "ocr" else 0.95,
        reference=match["reference"],
        foreign_currency=match["fx"].upper() if match["fx"] else None,
        foreign_amount=(
            Decimal(match["original"].replace(",", "")) if match["original"] else None
        ),
    )


@dataclass
class Statement:
    """Extracted transactions and non-sensitive review pointers."""

    bank: str = "Unknown"
    account_last_four: Optional[str] = None
    period: Optional[Period] = None
    transactions: List[Transaction] = field(default_factory=list)
    review: List[str] = field(default_factory=list)

    @classmethod
    def from_header(cls, text: str) -> "Statement":
        """Read bank hints, the last four digits and the printed billing period."""
        statement = cls()
        for pattern, name in [
            (r"\bchase\b", "Chase"),
            (r"\bciti(?:bank)?\b", "Citi"),
            (r"\b(?:american express|amex)\b", "Amex"),
        ]:
            if re.search(pattern, text[:800], re.I):
                statement.bank = name
                break
        last = re.search(r"(?:ending in|[x*]{3,})\s*(\d{4})\b", text, re.I)
        if last:
            statement.account_last_four = last[1]
        period = _PERIOD.search(text)
        if period:
            try:
                start, end = _resolve(period[1]), _resolve(period[2])
                if start > end:
                    raise ValueError("Reversed period")
                statement.period = start, end
            except ValueError:
                statement.review.append("Check statement dates")
        return statement

    def _append(self, row: Transaction, seen: Set[tuple], where: str) -> None:
        key = (
            row.reference,
            row.date,
            row.merchant,
            row.amount,
            row.currency,
            row.kind,
            row.foreign_currency,
            row.foreign_amount,
        )
        if key in seen:
            self.review.append(f"{where} — check duplicate")
            if row.reference:
                return
            row.possible_duplicate = True
            row.confidence = 0.4
        seen.add(key)
        self.transactions.append(row)

    def add_pages(self, pages: List[Page], currency: str) -> None:
        """Keep uncertain rows visible for correction instead of guessing."""
        seen: Set[tuple] = set()
        for page, (text, source) in enumerate(pages, 1):
            if source == "ocr":
                self.review.append(f"Page {page} — verify scanned values")
            candidates = 0
            for index, raw in enumerate(text.splitlines(), 1):
                line = raw.strip()
                if not _FIRST.match(line):
                    continue
                candidates += 1
                where = f"Page {page}, line {index}"
                try:
                    row = _parse_row(line, self, currency, page, source)
                except ValueError:
                    self.review.append(f"{where} — check date or amount")
                    continue
                self._append(row, seen, where)
            if not candidates:
                self.review.append(f"Page {page} — no supported rows")


class PDFProcessor:
    """Read US-style date columns or ISO dates in text and scanned PDFs."""

    def __init__(self, ocr: Optional[OCRProcessor] = None):
        """Reuse the same local OCR language settings as receipts."""
        self.ocr = ocr or OCRProcessor()

    @staticmethod
    def parse(text: str, currency: str = "USD") -> Statement:
        """Parse statement text, with form feeds representing page breaks."""
        statement = Statement.from_header(text)
        statement.add_pages([(p, "text") for p in text.split("\f")], currency)
        return statement

    def _page(self, page: pdfplumber.page.Page) -> Page:
        try:
            text = page.extract_text()
            if text.strip():
                return text, "text"
            if not page.images or page.width * page.height > 4_000_000:
                return "", "unreadable"
            image = page.to_image(resolution=180).original
            return self.ocr.recognize(image).text, "ocr"
        except (ValueError, PDFException, PdfminerException, *OCR_ERRORS):
            return "", "unreadable"

    def read(self, path: Path, currency: str = "USD") -> Statement:
        """Read one PDF locally. Preserve good pages even if a page is unreadable."""
        try:
            with pdfplumber.open(path) as doc:
                pages = [self._page(page) for page in doc.pages]
        except (OSError, PDFException, ValueError, PdfminerException) as error:
            raise ValueError("PDF unreadable, encrypted or corrupt") from error
        if not pages:
            raise ValueError("PDF contains no pages")
        statement = Statement.from_header("\n".join(p[0] for p in pages))
        statement.add_pages(pages, currency)
        return statement
