"""Exercise the complete review and export path using temporary files."""

import csv
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from src.review import main
from tests.test_ocr import ticket
from tests.test_receipts import CAFE
from tests.test_statements import ROWS, make_pdf

CONFIG = ["--config", "examples/hk.json"]


def run(action, source, destination, *extra):
    return main([action, str(source), *CONFIG, "--output", str(destination), *extra])


def test_empty_selection_never_creates_a_csv(tmp_path):
    paper = tmp_path / "ticket.txt"
    paper.write_text(CAFE)
    draft = tmp_path / "review.json"
    assert run("prepare", paper, draft, "--account", "Wallet") == 0
    assert draft.stat().st_mode & 0o077 == 0
    doc = json.loads(draft.read_text())
    row = doc["records"][0]
    assert not row["approved"] and row["amount"] == "23.20"
    assert row["category"] == "餐飲" and row["subcategory"] == "咖啡"
    output = tmp_path / "rows.csv"
    assert run("export", draft, output) != 0
    assert not output.exists()
    row["approved"] = True
    draft.write_text(json.dumps(doc))
    assert run("export", draft, output) == 0
    data = list(csv.reader(output.read_text().splitlines()))
    assert data[0] == "日期,类型,金额,货币,分类,账户,描述,标签,地点,状态".split(",")
    assert data[1] == [
        "2026-12-18 08:15:00",
        "expense",
        "23.20",
        "HKD",
        "咖啡",
        "Wallet",
        "Example Cafe",
        "",
        "",
        "未核对",
    ]
    assert run("export", draft, output) != 0
    assert output.read_text().count("Example Cafe") == 1
    links = tmp_path / "preview.txt"
    assert run("preview", draft, links) == 0
    url = links.read_text().strip()
    params = parse_qs(urlsplit(url).query)
    assert url.startswith("moze://new?")
    assert params["amount"] == ["23.20"] and params["subcategory"] == ["咖啡"]
    assert params["date"] == ["2026.12.18"]


@pytest.mark.skipif(not shutil.which("tesseract"), reason="requires local OCR")
def test_image_to_ledger_guards_against_lost_cent(tmp_path):
    image = tmp_path / "example.png"
    ticket().save(image)
    draft = tmp_path / "review.json"
    assert run("prepare", image, draft, "--account", "Wallet") == 0
    doc = json.loads(draft.read_text())
    assert doc["records"][0]["amount"] == "19.90"
    assert doc["records"][0]["evidence"]["ocr_confidence"] > 0.5
    doc["records"][0]["approved"] = True
    draft.write_text(json.dumps(doc))
    output = tmp_path / "import.csv"
    assert run("export", draft, output) != 0
    assert not output.exists()
    assert run("export", draft, output, "--exact-cents-importer") == 0
    assert "19.90,HKD,咖啡,Wallet" in output.read_text()


def test_pdf_credits_and_partial_rows_stay_in_review(tmp_path):
    pdf, draft = tmp_path / "test.pdf", tmp_path / "pending.json"
    make_pdf(pdf, [ROWS + ["01/04 CHARGE ???"]])
    assert run("prepare", pdf, draft, "--account", "Card") == 0
    data = json.loads(draft.read_text())
    assert data["warnings"] and len(data["records"]) == 5
    assert data["records"][2]["evidence"]["foreign_amount"] == "15.50"
    assert data["records"][3]["kind"] == "credit"
    assert not any(item["approved"] for item in data["records"])
    data["records"][0].update(approved=True, amount="17.50")
    draft.write_text(json.dumps(data))
    output = tmp_path / "import.csv"
    assert run("export", draft, output) == 0
    assert len(output.read_text().splitlines()) == 2
    assert "REFUND" not in output.read_text()


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "credit"},
        {"kind": "interest"},
        {"merchant": "=SUM(A1)"},
        {"merchant": 'The "Shop"'},
        {"date": "2026-02-29"},
        {"time": "25:00"},
        {"amount": "-8"},
        {"amount": "1.234"},
        {"amount": None},
        {"account": "Private Account"},
        {"subcategory": "Other"},
        {"currency": "USD"},
        {"approved": "yes"},
    ],
)
def test_invalid_reviewed_data_does_not_leave_partial_files(tmp_path, change):
    path, out = tmp_path / "input.json", tmp_path / "import.csv"
    row = {
        "account": "Wallet",
        "amount": "22.00",
        "currency": "HKD",
        "merchant": "Cafe",
        "date": "2026-12-18",
        "kind": "expense",
        "category": "餐飲",
        "subcategory": "咖啡",
        "approved": True,
    }
    path.write_text(json.dumps({"records": [row, dict(row, **change)]}))
    assert run("export", path, out) != 0
    assert not out.exists()


def test_convert_old_settings_and_remember_one_user_choice(tmp_path):
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    data = json.loads(Path("examples/hk.json").read_text())
    data.pop("version")
    old.write_text(json.dumps(data))
    assert (
        main(
            [
                "config",
                str(old),
                "--output",
                str(new),
                "--correct",
                "Old Shop",
                "餐飲",
                "午餐",
            ]
        )
        == 0
    )
    updated = json.loads(new.read_text())
    assert updated["version"] == 1
    assert updated["merchant_mapping"]["Old Shop"]["subcategory"] == "午餐"
    assert json.loads(old.read_text()) == data


def test_vision_backend_is_opt_in_and_never_falls_back_to_network(
    tmp_path, monkeypatch
):
    image = tmp_path / "receipt.png"
    ticket().save(image)
    draft = tmp_path / "pending.json"
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert run("prepare", image, draft, "--account", "Wallet", "--ocr", "vision") == 2
    assert not draft.exists()


def test_identical_leaf_labels_are_not_silently_matched_to_the_wrong_parent(tmp_path):
    account = tmp_path / "config.json"
    data = json.loads(Path("examples/hk.json").read_text())
    data["categories"]["其他"] = ["咖啡"]
    account.write_text(json.dumps(data))
    src, dest = tmp_path / "ready.json", tmp_path / "import.csv"
    src.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "account": "Wallet",
                        "amount": "5.00",
                        "currency": "HKD",
                        "date": "2026-12-01",
                        "merchant": "Cafe",
                        "category": "餐飲",
                        "subcategory": "咖啡",
                        "approved": True,
                    }
                ]
            }
        )
    )
    assert (
        main(["export", str(src), "--config", str(account), "--output", str(dest)]) != 0
    )
    assert not dest.exists()
