"""Offline expense review and export. No subcommand writes to a live ledger."""

import argparse
import csv
import io
import os
import sys
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from .config import Settings
from .core.ai_extractor import Money, extract_receipt, local_model
from .core.moze_integrator import MOZEIntegrator
from .core.ocr_processor import OCR_ERRORS, OCRProcessor
from .core.pdf_processor import PDFProcessor

_HEADER = "日期,类型,金额,货币,分类,账户,描述,标签,地点,状态".split(",")


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: StrictBool = False
    account: str
    kind: Literal["expense", "income", "credit", "interest"] = "expense"
    date: Optional[str] = None
    time: Optional[str] = None
    amount: Optional[Money] = None
    currency: Optional[str] = None
    merchant: Optional[str] = None
    category: Optional[str] = None
    subcategory: Optional[str] = None
    evidence: Dict[str, Any] = Field(default_factory=dict)

    def check(self, settings: Settings) -> None:
        if self.kind not in {"expense", "income"}:
            raise ValueError("Resolve refunds, interest and credits manually")
        if self.account not in settings.accounts:
            raise ValueError("Unknown account")
        if settings.accounts[self.account].currency != self.currency:
            raise ValueError("Check account and transaction currencies")
        if self.subcategory not in settings.categories.get(self.category or "", []):
            raise ValueError("Unknown category pair")
        if (
            not self.amount
            or not self.date
            or not self.merchant
            or not self.merchant.strip()
        ):
            raise ValueError("Missing amount, date or merchant")
        stamp = f"{self.date} {self.time or '00:00'}"
        fmt = "%Y-%m-%d %H:%M"
        if datetime.strptime(stamp, fmt).strftime(fmt) != stamp:
            raise ValueError("Expected YYYY-MM-DD and HH:MM")

    def preview(self) -> str:
        return MOZEIntegrator().build_preview_url(
            {
                "date": (self.date or "").replace("-", "."),
                "time": self.time,
                "amount": f"{self.amount:.2f}",
                "currency": self.currency,
                "category": self.category,
                "subcategory": self.subcategory,
                "account": self.account,
                "store": self.merchant,
            }
        )

    def csv_fields(self, exact_cents: bool) -> List[str]:
        amount = self.amount or Decimal(0)
        if not exact_cents and int(float(amount) * 100) != int(amount * 100):
            raise ValueError(
                "Legacy CSV importer would lose cents. Use a fixed importer"
            )
        names = [self.subcategory or "", self.account, self.merchant or ""]
        for value in names:
            if (
                not value.isprintable()
                or '"' in value
                or value.lstrip().startswith(("=", "+", "-", "@"))
            ):
                raise ValueError("Review characters incompatible with CSV import")
        return [
            f"{self.date} {self.time or '00:00'}:00",
            self.kind,
            f"{amount:.2f}",
            self.currency or "",
            *names,
            "",
            "",
            "未核对",
        ]


class _Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records: List[_Draft]
    warnings: List[str] = Field(default_factory=list)


def _prepare(args: argparse.Namespace, settings: Settings) -> _Batch:
    if args.account not in settings.accounts:
        raise ValueError("Account must be defined in settings")
    currency = settings.accounts[args.account].currency
    ocr = OCRProcessor(args.language, backend=args.ocr)
    if args.input.suffix.lower() == ".pdf":
        statement = PDFProcessor(ocr).read(args.input, currency)
        records = [
            _Draft(
                account=args.account,
                date=t.date,
                merchant=t.merchant,
                amount=t.amount,
                currency=t.currency,
                kind=t.kind,
                evidence=asdict(t),
            )
            for t in statement.transactions
        ]
        batch = _Batch(records=records, warnings=statement.review)
    else:
        confidence = None
        if args.input.suffix.lower() == ".txt":
            text = args.input.read_text(encoding="utf-8-sig")
        else:
            scan = ocr.extract_text(args.input)
            text, confidence = scan.text, scan.confidence
        model = local_model(args.model) if args.model else None
        receipt = extract_receipt(text, default_currency=currency, model=model)
        evidence = receipt.model_dump()
        evidence["ocr_confidence"] = confidence
        row = _Draft(
            account=args.account,
            amount=receipt.amount,
            date=receipt.date,
            time=receipt.time,
            currency=receipt.currency,
            merchant=receipt.merchant,
            evidence=evidence,
        )
        batch = _Batch(records=[row], warnings=receipt.warnings)
    for row in batch.records:
        pair = settings.suggest(row.merchant or "")
        if pair:
            row.category, row.subcategory = pair.category, pair.subcategory
    return batch


def _render(args: argparse.Namespace, settings: Settings) -> str:
    if args.action == "prepare":
        return _prepare(args, settings).model_dump_json(indent=2) + "\n"
    batch = _Batch.model_validate_json(args.input.read_bytes())
    chosen = [row for row in batch.records if row.approved]
    if not chosen:
        raise ValueError("No manually approved records")
    for row in chosen:
        row.check(settings)
    if args.action == "preview":
        return "".join(row.preview() + "\n" for row in chosen)
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(_HEADER)
    for row in chosen:
        if sum(row.subcategory in group for group in settings.categories.values()) != 1:
            raise ValueError("CSV requires unique subcategory names")
        writer.writerow(row.csv_fields(args.exact_cents_importer))
    return output.getvalue()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "preview", "export", "config"):
        sub = actions.add_parser(name)
        sub.add_argument("input", type=Path)
        sub.add_argument("--output", type=Path, required=True, help="New file only")
        if name == "config":
            sub.add_argument("--correct", nargs=3, metavar=("SHOP", "PARENT", "CHILD"))
        else:
            sub.add_argument("--config", type=Path, required=True)
        if name == "prepare":
            sub.add_argument("--account", required=True)
            sub.add_argument("--language", default="eng")
            sub.add_argument(
                "--ocr", choices=["tesseract", "vision"], default="tesseract"
            )
            sub.add_argument("--model", help="Optional local Ollama model for receipts")
        if name == "export":
            sub.add_argument(
                "--exact-cents-importer",
                action="store_true",
                help="The destination reads decimals exactly",
            )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Validate all input before creating a private new output file."""
    args = _parser().parse_args(argv)
    try:
        if args.action == "config":
            settings = Settings.load(args.input)
            if args.correct:
                settings = settings.corrected(*args.correct)
            settings.save(args.output)
        else:
            text = _render(args, Settings.load(args.config))
            fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
    except ValidationError as error:
        first = error.errors(include_input=False)[0]
        print("Invalid input at", *first["loc"], first["type"], file=sys.stderr)
        return 2
    except FileExistsError:
        print("Output already exists. Choose a new filename.", file=sys.stderr)
        return 2
    except OCR_ERRORS as error:
        print("Local file or OCR error:", type(error).__name__, file=sys.stderr)
        return 2
    except ValueError as error:
        print("Review required:", str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
